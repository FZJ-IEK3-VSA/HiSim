//! HiSim's `MoreAdvancedHeatPumpHPLib` as a whole Rust component, mirroring `heat_pump.py`: its construction from
//! the realized configuration, its `i_save_state`, `i_restore_state` and `i_simulate`, and the hplib result cache.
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

use hisim_component::numbers::{py_float_repr, py_floor, py_max, py_min, py_round};
use hisim_component::{
    Component, Fields, Handover, InputPort, Memento, Outputs, PythonNumber, Refusal, StateRecord, StateValue, Step,
};
use hisim_hydronics::engine as hydronics;
use serde_json::Value;

use crate::backup_rod::{
    backup_heating_rod_heating, backup_heating_rod_rated_power_in_watt, CircuitRequest, CompressorOffer,
    RodAssistedHeating,
};
use crate::carnot_cop::{carnot_cop, HeatPump};
use crate::hplib::get_parameters;
use crate::hplib_operation::{
    CoolingPoint, HeatPumpEnergyTotals, HeatPumpOperation, HeatPumpSwitchCounters, HplibResult, ModeTrack, RunTimers,
    SpaceHeatingPowerRange, StepConditions,
};
use crate::ports::{HeatPumpDhwInputs, HeatPumpDhwOutputs, HeatPumpInputs, HeatPumpOutputs, HeatPumpPrimaryOutputs};
use crate::pumps::constant_flow_pump_design_flow;
use crate::seasonal_cop::{ScopCalibration, StandardizedSeasonalCop};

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

hisim_component::state_record! {
    /// The heat pump's state between steps (`MoreAdvancedHeatPumpHPLibState`): both tracks of its mode and run timers,
    /// its running totals and counters.
    pub struct HeatPumpState {
        /// How long the control track has been heating, in s.
        time_on_heating: i64,
        /// How long the control track has been off, in s.
        time_off: i64,
        /// How long the heat pump has been cooling, in s.
        time_on_cooling: i64,
        /// The control mode of the step before: 1 space heating, 2 hot water, -1 cooling, 0 off.
        on_off_previous: f64,
        /// How long the published track has been heating, in s.
        published_time_on_heating: i64,
        /// How long the published track has been off, in s.
        published_time_off: i64,
        /// The published mode of the step before.
        published_on_off_previous: f64,
        /// The running total of the heat of both circuits, in Wh.
        cumulative_thermal_energy_tot_in_watt_hour: f64,
        /// The running total of the space-heating heat, in Wh.
        cumulative_thermal_energy_space_heating_in_watt_hour: f64,
        /// The running total of the hot-water heat, in Wh.
        cumulative_thermal_energy_dhw_in_watt_hour: f64,
        /// The running total of all electricity, in Wh.
        cumulative_electrical_energy_tot_in_watt_hour: f64,
        /// The running total of the space-heating electricity, in Wh.
        cumulative_electrical_energy_space_heating_in_watt_hour: f64,
        /// The running total of the hot-water electricity, in Wh.
        cumulative_electrical_energy_dhw_in_watt_hour: f64,
        /// Switches into space heating.
        counter_switch_space_heating: i64,
        /// Switches into hot water.
        counter_switch_dhw: i64,
        /// Switches from off into any mode.
        counter_onoff: i64,
        /// The lift of the water across the machine at the end of the last step, in K.
        delta_t_secondary_side: f64,
        /// The temperature difference across the source circuit, in K.
        delta_t_primary_side: f64,
    }
}

/// The key of the hplib result cache: the rounded source, return and ambient temperatures, the mode and the
/// operation mode; not the minimal thermal power.
type CacheKey = (u64, u64, u64, i32, &'static str);

/// The key of the space-heating power-range memo: the source, ambient and start-of-step store temperatures.
type PowerRangeKey = (f64, f64, f64);

/// The heat pump component's step: everything `i_simulate`, `i_save_state` and `i_restore_state` read and write.
#[derive(Debug, Clone)]
pub struct HeatPumpTwin {
    /// Whether the brine circuit may cool the building passively.
    passive_cooling_with_brine: bool,
    /// Whether the space-heating buffer sits parallel to the machine.
    parallel_storage: bool,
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
    /// The nominal flow on the secondary side, in kg/s, which passive cooling circulates; None if unset.
    m_dot_ref: Option<f64>,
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
    /// The state between steps and the copy saved at the start of the step, which every pass restores.
    state: Memento<HeatPumpState>,
    /// hplib's answers at grid points, computed once per run and not part of the state.
    calculation_cache: HashMap<CacheKey, HplibResult>,
    /// The last space-heating power range computed, with the temperatures it was computed at.
    space_heating_power_range_memo: Option<(PowerRangeKey, SpaceHeatingPowerRange)>,
    /// The inputs every configuration declares.
    inputs: HeatPumpInputs,
    /// The hot-water inputs, declared with hot-water preparation only.
    dhw_inputs: Option<HeatPumpDhwInputs>,
    /// The space-heating set temperature, declared with a storage in series, none, or passive cooling.
    space_heating_set_temperature: Option<InputPort>,
    /// The outputs every configuration declares.
    outputs: HeatPumpOutputs,
    /// The hot-water outputs, declared with hot-water preparation only.
    dhw_outputs: Option<HeatPumpDhwOutputs>,
    /// The source circuit's outputs, declared for a brine or water source (hplib groups 2, 3, 5 and 6).
    primary_outputs: Option<HeatPumpPrimaryOutputs>,
}

/// The path of hplib's lift in the snapshot, the one state value outside the state dataclass.
const DELTA_T_PATH: &str = "heatpump.hplib_heat_pump.delta_t";

/// The smallest thermal power hplib's generic fit accepts at the set point, in W.
const MINIMAL_SET_THERMAL_OUTPUT_POWER_IN_WATT: f64 = 1.0;

/// The largest standardised SCOP a configuration may state.
const MAXIMUM_STANDARDIZED_SCOP: f64 = 10.0;

/// The hplib groups whose machine has a source circuit of its own (brine or water), which publishes its outputs.
const GROUPS_WITH_PRIMARY_CIRCUIT: [i64; 4] = [2, 3, 5, 6];

impl Component for HeatPumpTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let config = Config::from_fields(&handover.config)?;
        let parameters = handover.parameters()?;
        let Construction {
            passive_cooling_with_brine,
            parallel_storage,
            cycling_mode,
            minimum_running_time_in_seconds,
            minimum_idle_time_in_seconds,
            minimum_thermal_output_power_in_watt,
            maximal_dhw_supply_temperature_in_celsius,
            m_dot_ref,
            fixed_flow_design_flow,
            electrical_input_power_brine_pump_in_watt,
            specific_heat_capacity_of_primary_fluid,
            rod_rated_electrical_power_in_watt,
            heatpump,
            scop_calibration,
            group_id,
        } = construct(&config, &handover.component_name)?;
        let with_domestic_hot_water_preparation = config.with_domestic_hot_water_preparation;
        let initial = initial_state();
        Ok(Self {
            passive_cooling_with_brine,
            parallel_storage,
            cycling_mode,
            minimum_running_time_in_seconds,
            minimum_idle_time_in_seconds,
            minimum_thermal_output_power_in_watt,
            maximal_dhw_supply_temperature_in_celsius,
            m_dot_ref,
            fixed_flow_design_flow,
            electrical_input_power_brine_pump_in_watt,
            specific_heat_capacity_of_primary_fluid,
            rod_rated_electrical_power_in_watt,
            heatpump,
            scop_calibration,
            seconds_per_timestep: parameters.seconds_per_timestep,
            state: Memento { current: initial.clone(), saved: initial },
            calculation_cache: HashMap::new(),
            space_heating_power_range_memo: None,
            inputs: HeatPumpInputs::bind(handover)?,
            dhw_inputs: with_domestic_hot_water_preparation.then(|| HeatPumpDhwInputs::bind(handover)).transpose()?,
            space_heating_set_temperature: (!parallel_storage || passive_cooling_with_brine)
                .then(|| InputPort::bind(handover, "SetHeatingTemperatureSH"))
                .transpose()?,
            outputs: HeatPumpOutputs::bind(handover)?,
            dhw_outputs: with_domestic_hot_water_preparation.then(|| HeatPumpDhwOutputs::bind(handover)).transpose()?,
            primary_outputs: GROUPS_WITH_PRIMARY_CIRCUIT
                .contains(&(group_id as i64))
                .then(|| HeatPumpPrimaryOutputs::bind(handover))
                .transpose()?,
        })
    }

    fn simulate(&mut self, _step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        let conditions = self.step_conditions(inputs);
        let power_range = self.space_heating_power_range_in_watt(&conditions, inputs)?;
        outputs.set(self.outputs.electrical_power_at_full_load, power_range.full_load_electrical_power_in_watt);
        outputs.set(self.outputs.electrical_power_at_minimum_load, power_range.minimum_load_electrical_power_in_watt);
        let timers = RunTimers {
            time_on_heating_in_seconds: self.state.current.time_on_heating,
            time_on_cooling_in_seconds: self.state.current.time_on_cooling,
            time_off_in_seconds: self.state.current.time_off,
        };
        let on_off_space_heating = self.inputs.on_off_switch_space_heating.value(inputs);
        let on_off_dhw = match self.dhw_inputs {
            Some(dhw_inputs) => dhw_inputs.on_off_switch_dhw.value(inputs),
            None => 0.0,
        };
        let mut on_off = if on_off_dhw != 0.0 { on_off_dhw } else { on_off_space_heating };
        if self.cycling_mode {
            let (Some(minimum_running_time_in_seconds), Some(minimum_idle_time_in_seconds)) =
                (self.minimum_running_time_in_seconds, self.minimum_idle_time_in_seconds)
            else {
                return Err(Refusal::value_error(
                    "When the cycling mode is true, the minimum running time and minimum idle time of the heat \
                     pump must be given an integer value.",
                ));
            };
            on_off = on_off_after_minimum_times(
                on_off,
                self.state.current.on_off_previous,
                &timers,
                minimum_running_time_in_seconds,
                minimum_idle_time_in_seconds,
            );
        }
        let actual_ratio = self.space_heating_actual_ratio(inputs, on_off, on_off_space_heating)?;
        let operation = self.operation_in_mode(on_off, &conditions, &timers, actual_ratio)?;
        let actual_ratio = validated_ratio(actual_ratio, "the heat pump's space-heating charge (actual ratio)")?;
        outputs.set(self.outputs.actual_part_load_ratio_space_heating, actual_ratio);
        let seconds_per_timestep = self.seconds_per_timestep;
        let published_on_off = published_mode(on_off, actual_ratio);
        let published_timers = RunTimers {
            time_on_heating_in_seconds: self.state.current.published_time_on_heating,
            time_on_cooling_in_seconds: self.state.current.time_on_cooling,
            time_off_in_seconds: self.state.current.published_time_off,
        };
        let control = ModeTrack { on_off, timers: advanced_run_timers(on_off, &timers, seconds_per_timestep)? };
        let published = ModeTrack {
            on_off: published_on_off,
            timers: advanced_run_timers(published_on_off, &published_timers, seconds_per_timestep)?,
        };
        self.publish_operation(outputs, &conditions, &operation, &control, &published)?;
        Ok(())
    }

    fn save_state(&mut self) {
        self.state.save();
    }

    fn restore_state(&mut self) {
        self.state.restore();
    }

    fn get_state(&self) -> Vec<(String, StateValue)> {
        let mut entries = Vec::with_capacity(2 * HeatPumpState::FIELDS.len() + 1);
        self.state.push_entries(&mut entries);
        entries.push((DELTA_T_PATH.to_string(), self.heatpump.delta_t.to_state_value()));
        entries
    }

    fn set_state(&mut self, path: &str, value: &StateValue) -> Result<(), Refusal> {
        if path == DELTA_T_PATH {
            self.heatpump.delta_t = PythonNumber::from_state_value(value, path)?;
            return Ok(());
        }
        self.state.set(path, value)?;
        Ok(())
    }
}

/// `PositionHotWaterStorageInSystemSetup`, by the wire spelling the realized configuration writes.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum PositionHotWaterStorageInSystemSetup {
    /// The space-heating buffer sits parallel to the machine.
    Parallel,
    /// The space-heating buffer sits in series with the machine.
    Series,
    /// The setup has no space-heating buffer.
    NoStorage,
}

impl PositionHotWaterStorageInSystemSetup {
    /// The enum member of the configuration's wire spelling.
    ///
    /// # Errors
    /// A `ValueError` refusal for a spelling the Python enum does not define.
    fn of_wire(name: &str) -> Result<Self, Refusal> {
        match name {
            "PARALLEL" => Ok(Self::Parallel),
            "SERIES" => Ok(Self::Series),
            "NO_STORAGE" => Ok(Self::NoStorage),
            other => {
                Err(Refusal::value_error(format!("'{other}' is not a valid PositionHotWaterStorageInSystemSetup")))
            }
        }
    }

    /// Whether the machine runs hplib's own flow, with the buffer parallel to it.
    fn is_parallel(self) -> bool {
        self == Self::Parallel
    }

    /// Whether the setup's constant water pump needs a nominal flow and a minimum thermal power.
    fn requires_fixed_flow(self) -> bool {
        matches!(self, Self::Series | Self::NoStorage)
    }
}

/// The realized `MoreAdvancedHeatPumpHPLibConfig` fields its `__init__` reads, by the type the class declares.
#[derive(Debug, Clone)]
struct Config {
    /// hplib's model name, or `"Generic"`.
    model: String,
    /// The primary-side fluid, compared lower-cased against the hplib group.
    fluid_primary_side: String,
    /// The hplib group of the generic fit, ignored for a named model.
    group_id: i64,
    /// The secondary-side flow temperature the fit is evaluated at, in degC.
    flow_temperature_in_celsius: f64,
    /// The highest supply temperature of the hot-water circuit, in degC.
    maximal_dhw_supply_temperature_in_celsius: f64,
    /// The stated W35 SCOP, or None.
    standardized_scop_en14825_w35: Option<f64>,
    /// The stated W55 SCOP, or None.
    standardized_scop_en14825_w55: Option<f64>,
    /// Whether the machine's minimum running and idle times take effect.
    cycling_mode: bool,
    /// The shortest run once switched on, in s, or None.
    minimum_running_time_in_seconds: Option<i64>,
    /// The shortest pause once switched off, in s, or None.
    minimum_idle_time_in_seconds: Option<i64>,
    /// The lowest thermal power the compressor modulates down to, in W.
    minimum_thermal_output_power_in_watt: f64,
    /// Where the space-heating buffer sits.
    position_hot_water_storage_in_system: PositionHotWaterStorageInSystemSetup,
    /// Whether the machine also heats domestic hot water.
    with_domestic_hot_water_preparation: bool,
    /// Whether the brine circuit may cool the building passively.
    passive_cooling_with_brine: bool,
    /// The brine or well pump's electricity, in W, or None for a machine without one.
    electrical_input_power_brine_pump_in_watt: Option<f64>,
    /// The nominal flow of the secondary side, in kg/s.
    massflow_nominal_secondary_side_in_kg_per_s: f64,
    /// The primary fluid's specific heat, in J/(kg K), or None.
    specific_heat_capacity_of_primary_fluid: Option<f64>,
    /// The primary-side temperature the fit is evaluated at, in degC.
    heating_reference_temperature_in_celsius: f64,
    /// The thermal power the fit is scaled to, in W.
    set_thermal_output_power_in_watt: f64,
    /// The backup heating rod's rated electrical power, in W.
    heating_rod_rated_electrical_power_in_watt: f64,
}

impl Config {
    /// Read the realized configuration's own fields with `Fields`, without the reader's generic validation.
    ///
    /// # Errors
    /// A `ValueError` refusal for a missing or mistyped field, or an unknown storage-position spelling.
    fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        Ok(Self {
            model: fields.str("model")?.to_string(),
            fluid_primary_side: fields.str("fluid_primary_side")?.to_string(),
            group_id: fields.i64("group_id")?,
            flow_temperature_in_celsius: fields.f64_or_nan("flow_temperature_in_celsius")?,
            maximal_dhw_supply_temperature_in_celsius: fields
                .f64_or_nan("maximal_dhw_supply_temperature_in_celsius")?,
            standardized_scop_en14825_w35: fields.optional_f64("standardized_scop_en14825_w35")?,
            standardized_scop_en14825_w55: fields.optional_f64("standardized_scop_en14825_w55")?,
            cycling_mode: fields.bool("cycling_mode")?,
            minimum_running_time_in_seconds: optional_i64(fields, "minimum_running_time_in_seconds")?,
            minimum_idle_time_in_seconds: optional_i64(fields, "minimum_idle_time_in_seconds")?,
            minimum_thermal_output_power_in_watt: fields.f64_or_nan("minimum_thermal_output_power_in_watt")?,
            position_hot_water_storage_in_system: PositionHotWaterStorageInSystemSetup::of_wire(
                fields.str("position_hot_water_storage_in_system")?,
            )?,
            with_domestic_hot_water_preparation: fields.bool("with_domestic_hot_water_preparation")?,
            passive_cooling_with_brine: fields.bool("passive_cooling_with_brine")?,
            electrical_input_power_brine_pump_in_watt: fields
                .optional_f64("electrical_input_power_brine_pump_in_watt")?,
            massflow_nominal_secondary_side_in_kg_per_s: fields
                .f64_or_nan("massflow_nominal_secondary_side_in_kg_per_s")?,
            specific_heat_capacity_of_primary_fluid: fields.optional_f64("specific_heat_capacity_of_primary_fluid")?,
            heating_reference_temperature_in_celsius: fields.f64_or_nan("heating_reference_temperature_in_celsius")?,
            set_thermal_output_power_in_watt: fields.f64_or_nan("set_thermal_output_power_in_watt")?,
            heating_rod_rated_electrical_power_in_watt: fields
                .f64_or_nan("heating_rod_rated_electrical_power_in_watt")?,
        })
    }
}

/// What `MoreAdvancedHeatPumpHPLib.__init__` derives from the configuration before its ports are declared.
#[derive(Debug, Clone)]
struct Construction {
    /// Whether the brine circuit may cool the building passively.
    passive_cooling_with_brine: bool,
    /// Whether the space-heating buffer sits parallel to the machine.
    parallel_storage: bool,
    /// Whether the machine is allowed to cycle.
    cycling_mode: bool,
    /// The shortest run once switched on, in s, or None.
    minimum_running_time_in_seconds: Option<f64>,
    /// The shortest pause once switched off, in s, or None.
    minimum_idle_time_in_seconds: Option<f64>,
    /// The lowest thermal power the compressor modulates down to, in W.
    minimum_thermal_output_power_in_watt: f64,
    /// The highest supply temperature of the hot-water circuit, in degC.
    maximal_dhw_supply_temperature_in_celsius: f64,
    /// The nominal secondary flow passive cooling circulates, in kg/s.
    m_dot_ref: Option<f64>,
    /// The fixed-flow pump's design flow, in kg/s, when the machine has one.
    fixed_flow_design_flow: Option<f64>,
    /// The brine or well pump's electricity, in W; 0 without a pump.
    electrical_input_power_brine_pump_in_watt: f64,
    /// The primary fluid's specific heat, in J/(kg K), or None.
    specific_heat_capacity_of_primary_fluid: Option<f64>,
    /// The backup heating rod's rated electrical power, in W.
    rod_rated_electrical_power_in_watt: f64,
    /// The hplib machine with the Carnot-efficiency COP.
    heatpump: HeatPump,
    /// The SCOP calibration solved from the stated ratings.
    scop_calibration: ScopCalibration,
    /// The hplib group of the parameter row, 1 to 6.
    group_id: f64,
}

/// An `Optional[int]` configuration field; `Fields` has no reader for a nullable integer.
///
/// # Errors
/// A `ValueError` refusal if the value is neither `null` nor an integral number.
fn optional_i64(fields: &Fields, key: &str) -> Result<Option<i64>, Refusal> {
    match fields.value(key)? {
        Value::Null => Ok(None),
        _ => fields.i64(key).map(Some),
    }
}

/// `MoreAdvancedHeatPumpHPLibState` as `__init__` initializes it: zeros, a 5 K secondary lift and no primary lift.
fn initial_state() -> HeatPumpState {
    HeatPumpState {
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
        delta_t_secondary_side: 5.0,
        delta_t_primary_side: 0.0,
    }
}

/// `MoreAdvancedHeatPumpHPLib.__init__` and `i_prepare_simulation`: derive the step's constants and refuse a bad
/// configuration, in Python's order. `i_prepare_simulation` itself does nothing.
///
/// # Errors
/// A `ValueError`, `KeyError`, `ConfigurationRefusedError`, `IndexError` or `OverflowError` refusal where the
/// Python constructor or hplib raises it.
fn construct(config: &Config, component_name: &str) -> Result<Construction, Refusal> {
    let t_in = python_int(config.heating_reference_temperature_in_celsius, "heating_reference_temperature_in_celsius")?;
    let t_out = python_int(config.flow_temperature_in_celsius, "flow_temperature_in_celsius")?;
    let thermal_power = refuse_an_impossible_thermal_power(config, component_name)?;
    let p_th_set = python_int(thermal_power, "set_thermal_output_power_in_watt")?;
    let brine_pump = config.electrical_input_power_brine_pump_in_watt.unwrap_or(0.0);
    let mass_flow = config.massflow_nominal_secondary_side_in_kg_per_s;
    validate_mass_flow(mass_flow)?;
    if config.position_hot_water_storage_in_system.requires_fixed_flow() && mass_flow == 0.0 {
        return Err(Refusal::value_error(
            "If system setup is without parallel hot water storage, nominal massflow and minimum thermal power of \
             the heat pump must be given an integer value due to constant massflow of water pump.",
        ));
    }
    let fixed_flow_design_flow = if mass_flow != 0.0 { Some(constant_flow_pump_design_flow(mass_flow)?) } else { None };
    validate_minimum_times(config)?;
    let params = get_parameters(&config.model, config.group_id, t_in, t_out, p_th_set)?;
    let heatpump = HeatPump::of_parameters(params)?;
    let scop_calibration = calibration_of(config, &heatpump, component_name)?;
    let rod_rated = backup_heating_rod_rated_power_in_watt(config.heating_rod_rated_electrical_power_in_watt)?;
    check_heat_source(config, heatpump.group_id(), brine_pump)?;
    Ok(Construction {
        passive_cooling_with_brine: config.passive_cooling_with_brine,
        parallel_storage: config.position_hot_water_storage_in_system.is_parallel(),
        cycling_mode: config.cycling_mode,
        minimum_running_time_in_seconds: config.minimum_running_time_in_seconds.map(|seconds| seconds as f64),
        minimum_idle_time_in_seconds: config.minimum_idle_time_in_seconds.map(|seconds| seconds as f64),
        minimum_thermal_output_power_in_watt: config.minimum_thermal_output_power_in_watt,
        maximal_dhw_supply_temperature_in_celsius: config.maximal_dhw_supply_temperature_in_celsius,
        m_dot_ref: Some(mass_flow),
        fixed_flow_design_flow,
        electrical_input_power_brine_pump_in_watt: brine_pump,
        specific_heat_capacity_of_primary_fluid: config.specific_heat_capacity_of_primary_fluid,
        rod_rated_electrical_power_in_watt: rod_rated,
        heatpump,
        scop_calibration,
        group_id: params.group_id,
    })
}

/// `MoreAdvancedHeatPumpHPLib.refuse_an_impossible_thermal_power`: the set power, finite and at least 1 W.
///
/// # Errors
/// A `ValueError` refusal for a non-finite power or one below 1 W.
fn refuse_an_impossible_thermal_power(config: &Config, component_name: &str) -> Result<f64, Refusal> {
    let power = config.set_thermal_output_power_in_watt;
    if !power.is_finite() || power < MINIMAL_SET_THERMAL_OUTPUT_POWER_IN_WATT {
        return Err(Refusal::value_error(format!(
            "{component_name}: the heat pump's set_thermal_output_power_in_watt must be a finite power of at \
             least {} W, got {} W: hplib's fit takes it in whole watts, and the buffer beside the machine is \
             sized from it.",
            MINIMAL_SET_THERMAL_OUTPUT_POWER_IN_WATT,
            py_float_repr(power)
        )));
    }
    Ok(power)
}

/// Python's `int(float)`: truncate toward zero, refusing the non-finite values Python cannot convert.
///
/// # Errors
/// A `ValueError` for NaN and an `OverflowError` for an infinity or a value beyond the integer's range.
fn python_int(value: f64, field_name: &str) -> Result<i64, Refusal> {
    if value.is_nan() {
        return Err(Refusal::value_error(format!("cannot convert float NaN to integer in {field_name}")));
    }
    if !value.is_finite() || value > i64::MAX as f64 || value < i64::MIN as f64 {
        return Err(Refusal::new("OverflowError", format!("cannot convert float infinity to integer in {field_name}")));
    }
    Ok(value.trunc() as i64)
}

/// `__init__`'s check of the nominal secondary flow: finite and at least 0 kg/s.
///
/// # Errors
/// A `ValueError` refusal for a negative or non-finite flow.
fn validate_mass_flow(mass_flow: f64) -> Result<(), Refusal> {
    if !mass_flow.is_finite() || mass_flow < 0.0 {
        return Err(Refusal::value_error(format!(
            "The heat pump's massflow_nominal_secondary_side_in_kg_per_s must be a finite mass flow of at least 0 \
             kg/s, got {} kg/s: the water pump circulates this flow through the secondary side.",
            py_float_repr(mass_flow)
        )));
    }
    Ok(())
}

/// `__init__`'s check of the two optional integer minimum times: at least 0 s.
///
/// A realized hand-over writes a non-finite optional time as `null`, which Python reads as `None`.
///
/// # Errors
/// A `ValueError` refusal naming the first negative time.
fn validate_minimum_times(config: &Config) -> Result<(), Refusal> {
    let times = [
        ("minimum_running_time_in_seconds", config.minimum_running_time_in_seconds),
        ("minimum_idle_time_in_seconds", config.minimum_idle_time_in_seconds),
    ];
    for (field_name, seconds) in times {
        if let Some(seconds) = seconds {
            if seconds < 0 {
                return Err(Refusal::value_error(format!(
                    "The heat pump's {field_name} must be a finite time of at least 0 s, got {seconds} s: 0 means no \
                     minimum, and a negative time would silently mean no minimum as well."
                )));
            }
        }
    }
    Ok(())
}

/// `MoreAdvancedHeatPumpHPLib.calibration_of`: check the stated SCOPs and solve their calibration.
///
/// # Errors
/// A `ValueError` for an impossible SCOP, group or solve, a `ConfigurationRefusedError` for W55 above W35, and a
/// `RuntimeError` if a bracketed solve does not converge.
fn calibration_of(config: &Config, heatpump: &HeatPump, component_name: &str) -> Result<ScopCalibration, Refusal> {
    let w35 = config.standardized_scop_en14825_w35;
    let w55 = config.standardized_scop_en14825_w55;
    if w35.is_none() && w55.is_none() {
        return Ok(ScopCalibration::default());
    }
    if let Some(value) = w35 {
        check_stated_scop(component_name, "standardized_scop_en14825_w35", value)?;
    }
    if let Some(value) = w55 {
        check_stated_scop(component_name, "standardized_scop_en14825_w55", value)?;
    }
    if let (Some(w35), Some(w55)) = (w35, w55) {
        if w55 > w35 {
            return Err(Refusal::new(
                "ConfigurationRefusedError",
                format!(
                    "{component_name}: the W55 SCOP {} is above the W35 SCOP {}; a unit rated for 55 °C water \
                     cannot outperform its 35 °C rating.",
                    py_float_repr(w55),
                    py_float_repr(w35)
                ),
            ));
        }
    }
    let group = heatpump.group_id();
    let Some(group_name) = StandardizedSeasonalCop::rated_group_name(group) else {
        return Err(Refusal::value_error(format!(
            "{component_name}: a standardised SCOP calibrates air/water (group 1) and brine/water (group 2) \
             machines only, and this one is hplib group {}.",
            py_float_repr(group)
        )));
    };
    let machine = format!("the {group_name} Carnot-efficiency COP");
    match ScopCalibration::of(heatpump, w35, w55, &machine) {
        Ok(calibration) => Ok(calibration),
        Err(error) if error.class_name == "ValueError" => {
            Err(Refusal::value_error(format!("{component_name}: {}", error.message)))
        }
        Err(error) => Err(error),
    }
}

/// One stated SCOP's range check of `calibration_of`.
///
/// # Errors
/// A `ValueError` refusal for a value not above 1 or above the maximum.
fn check_stated_scop(component_name: &str, field_name: &str, value: f64) -> Result<(), Refusal> {
    if !(1.0 < value && value <= MAXIMUM_STANDARDIZED_SCOP) {
        return Err(Refusal::value_error(format!(
            "{component_name}: {field_name} is {}; a standardised SCOP is above 1 and at most {}.",
            py_float_repr(value),
            py_float_repr(MAXIMUM_STANDARDIZED_SCOP)
        )));
    }
    Ok(())
}

/// `__init__`'s checks that the primary fluid and its parameters fit the selected hplib group.
///
/// # Errors
/// A `KeyError` refusal for the first mismatch the Python constructor names.
fn check_heat_source(config: &Config, group: f64, brine_pump: f64) -> Result<(), Refusal> {
    let fluid = config.fluid_primary_side.to_lowercase();
    let mismatched_fluid = || Refusal::new("KeyError", "HP modell does not fit to heat source in config!");
    if group == 1.0 || group == 4.0 {
        if fluid != "air" {
            return Err(mismatched_fluid());
        }
        if config.passive_cooling_with_brine {
            return Err(Refusal::new(
                "KeyError",
                "HP modell with air as heat source does not support passive cooling with brine!",
            ));
        }
        if brine_pump != 0.0 {
            return Err(Refusal::new(
                "KeyError",
                "HP modell with air as heat source does not support electrical input power for brine pump!",
            ));
        }
    }
    if group == 2.0 || group == 5.0 {
        if fluid != "brine" {
            return Err(mismatched_fluid());
        }
        if matches!(config.specific_heat_capacity_of_primary_fluid, Some(value) if value == 0.0) {
            return Err(Refusal::new(
                "KeyError",
                "HP modell with brine/water as heat source need config parameter \
                 specific_heat_capacity_of_primary_fluid! --> connection with information class of heat source",
            ));
        }
        if brine_pump == 0.0 {
            return Err(Refusal::new(
                "KeyError",
                "HP modell with brine/water as heat source need config parameter \
                 electrical_input_power_brine_pump_in_watt!",
            ));
        }
    }
    if group == 3.0 || group == 6.0 {
        if fluid != "water" {
            return Err(mismatched_fluid());
        }
        if brine_pump == 0.0 {
            return Err(Refusal::new(
                "KeyError",
                "HP modell with brine/water as heat source need config parameter \
                 electrical_input_power_brine_pump_in_watt!",
            ));
        }
    }
    Ok(())
}

impl HeatPumpTwin {
    /// The temperatures the heat pump reads in this step.
    fn step_conditions(&self, inputs: &[f64]) -> StepConditions {
        StepConditions {
            source_temperature_in_celsius: self.inputs.t_in_primary.value(inputs),
            ambient_temperature_in_celsius: self.inputs.t_amb.value(inputs),
            space_heating_return_temperature_in_celsius: self.inputs.t_in_secondary_space_heating.value(inputs),
            hot_water_return_temperature_in_celsius: self
                .dhw_inputs
                .map_or(0.0, |dhw_inputs| dhw_inputs.t_in_secondary_dhw.value(inputs)),
            space_heating_set_temperature_in_celsius: self.space_heating_set_temperature.map(|port| port.value(inputs)),
            hot_water_supply_set_temperature_in_celsius: self
                .dhw_inputs
                .map(|dhw_inputs| dhw_inputs.supply_temperature_set_for_dhw_in_celsius.value(inputs)),
        }
    }

    /// The compressor's space-heating electricity at full and at minimum load at the step's start temperatures.
    fn space_heating_power_range_in_watt(
        &mut self,
        conditions: &StepConditions,
        inputs: &[f64],
    ) -> Result<SpaceHeatingPowerRange, Refusal> {
        let start_temperature_in_celsius = if self.inputs.space_heating_storage_start_temperature.is_connected() {
            self.inputs.space_heating_storage_start_temperature.value(inputs)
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
        self.heatpump.delta_t = PythonNumber::float(NOMINAL_LIFT_IN_KELVIN);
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
            &CircuitRequest {
                part_load_ratio: 1.0,
                mass_flow_in_kg_per_second: results.mass_flow_in_kg_per_second,
                return_temperature_in_celsius: start_temperature_in_celsius,
                required_outlet_temperature_in_celsius: results.outlet_temperature_in_celsius,
            },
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
        circuit: &CircuitRequest,
    ) -> Result<RodAssistedHeating, Refusal> {
        let maximal_outlet_in_celsius = self.heatpump.maximal_outlet_temperature_in_celsius(
            conditions.source_temperature_in_celsius,
            conditions.ambient_temperature_in_celsius,
        );
        let mut compressor_cop = results.cop;
        if circuit.required_outlet_temperature_in_celsius > maximal_outlet_in_celsius {
            compressor_cop =
                self.compressor_cop_at_outlet(conditions.source_temperature_in_celsius, maximal_outlet_in_celsius);
        }
        let compressor = CompressorOffer {
            thermal_capacity_in_watt: results.thermal_power_in_watt,
            maximal_outlet_temperature_in_celsius: maximal_outlet_in_celsius,
            cop: compressor_cop,
        };
        backup_heating_rod_heating(circuit, &compressor, self.rod_rated_electrical_power_in_watt)
    }

    /// The compressor's calibrated COP of heating at a source and an outlet temperature.
    fn compressor_cop_at_outlet(&self, source_temperature_in_celsius: f64, outlet_temperature_in_celsius: f64) -> f64 {
        carnot_cop(self.heatpump.source_type, source_temperature_in_celsius, outlet_temperature_in_celsius)
            * self.scop_calibration.factor(outlet_temperature_in_celsius)
    }

    /// The actual ratio, the fraction of the step the space-heating charge runs.
    fn space_heating_actual_ratio(
        &self,
        inputs: &[f64],
        on_off: f64,
        on_off_space_heating: f64,
    ) -> Result<f64, Refusal> {
        if on_off == 1.0 && on_off_space_heating == 1.0 {
            if !self.inputs.requested_part_load_ratio_space_heating.is_connected() {
                return Ok(1.0);
            }
            return validated_ratio(
                self.inputs.requested_part_load_ratio_space_heating.value(inputs),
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
        Err(Refusal::value_error("Unknown mode for Advanced HPLib On_Off."))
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
    fn hot_water(&mut self, conditions: &StepConditions, timers: &RunTimers) -> Result<HeatPumpOperation, Refusal> {
        self.heatpump.delta_t = PythonNumber::float(NOMINAL_LIFT_IN_KELVIN);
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
        self.heatpump.delta_t = PythonNumber::float(NOMINAL_LIFT_IN_KELVIN);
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
            &CircuitRequest {
                part_load_ratio,
                mass_flow_in_kg_per_second: results.mass_flow_in_kg_per_second,
                return_temperature_in_celsius: return_in_celsius,
                required_outlet_temperature_in_celsius: results.outlet_temperature_in_celsius,
            },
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
        let Some(set_temperature_in_celsius) = conditions.space_heating_set_temperature_in_celsius else {
            return Err(Refusal::new("AssertionError", "the fixed-flow modes read the space-heating set temperature"));
        };
        let Some(design_mass_flow_in_kg_per_second) = self.fixed_flow_design_flow else {
            return Err(Refusal::new(
                "AssertionError",
                "the fixed-flow modes require a nominal flow, checked when built",
            ));
        };
        let return_in_celsius = conditions.space_heating_return_temperature_in_celsius;
        let mut lift_in_kelvin = py_min(set_temperature_in_celsius - return_in_celsius, NOMINAL_LIFT_IN_KELVIN);
        if lift_in_kelvin == 0.0 {
            lift_in_kelvin = VANISHING_LIFT_IN_KELVIN;
        }
        self.heatpump.delta_t = PythonNumber::float(lift_in_kelvin);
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
            &CircuitRequest {
                part_load_ratio,
                mass_flow_in_kg_per_second: pumped.0,
                return_temperature_in_celsius: return_in_celsius,
                required_outlet_temperature_in_celsius: pumped.1,
            },
        )?;
        self.heatpump.delta_t = PythonNumber::float(heating.outlet_temperature_in_celsius - return_in_celsius);
        Ok(HeatPumpOperation::space_heating(
            conditions,
            &heating,
            self.electrical_input_power_brine_pump_in_watt,
            results.eer,
        ))
    }

    /// A hot-water step with a parallel storage: hplib's flow, its outlet capped, the heat the flow carries.
    fn hot_water_at_hplib_flow(&mut self, conditions: &StepConditions) -> Result<HeatPumpOperation, Refusal> {
        let return_in_celsius = conditions.hot_water_return_temperature_in_celsius;
        let results = self.hplib_result(
            conditions,
            return_in_celsius,
            1,
            HEATING_DHW_OPERATION_MODE,
            HOT_WATER_MINIMAL_THERMAL_POWER_IN_WATT,
        )?;
        let Some(set_supply_in_celsius) = conditions.hot_water_supply_set_temperature_in_celsius else {
            return Err(Refusal::new("AssertionError", "a hot-water step reads the hot-water set temperature"));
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
            &CircuitRequest {
                part_load_ratio: 1.0,
                mass_flow_in_kg_per_second: results.mass_flow_in_kg_per_second,
                return_temperature_in_celsius: return_in_celsius,
                required_outlet_temperature_in_celsius: outlet_in_celsius,
            },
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
            return Err(Refusal::new(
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
        let Some(set_supply_in_celsius) = conditions.hot_water_supply_set_temperature_in_celsius else {
            return Err(Refusal::new("AssertionError", "a hot-water step reads the hot-water set temperature"));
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
            &CircuitRequest {
                part_load_ratio: 1.0,
                mass_flow_in_kg_per_second: pumped.0,
                return_temperature_in_celsius: return_in_celsius,
                required_outlet_temperature_in_celsius: outlet_in_celsius,
            },
        )?;
        Ok(HeatPumpOperation::hot_water(
            conditions,
            &heating,
            self.electrical_input_power_brine_pump_in_watt,
            results.eer,
        ))
    }

    /// A passive cooling step through the brine: the nominal flow cooled by up to 5 K, no compressor.
    fn passive_cooling(&mut self, conditions: &StepConditions) -> Result<HeatPumpOperation, Refusal> {
        let Some(set_temperature_in_celsius) = conditions.space_heating_set_temperature_in_celsius else {
            return Err(Refusal::new("AssertionError", "passive cooling reads the space-heating set temperature"));
        };
        let return_in_celsius = conditions.space_heating_return_temperature_in_celsius;
        let Some(mass_flow_in_kg_per_second) = self.m_dot_ref else {
            return Err(Refusal::new(
                "TypeError",
                "passive cooling circulates the nominal flow m_dot_ref, which is None",
            ));
        };
        let mut lift_in_kelvin = py_min(return_in_celsius - set_temperature_in_celsius, NOMINAL_LIFT_IN_KELVIN);
        if lift_in_kelvin == 0.0 {
            lift_in_kelvin = VANISHING_LIFT_IN_KELVIN;
        }
        self.heatpump.delta_t = PythonNumber::float(lift_in_kelvin);
        let outlet_in_celsius = return_in_celsius - self.heatpump.delta_t.value;
        let thermal_power_in_watt =
            hydronics::circuit_power_w(mass_flow_in_kg_per_second, outlet_in_celsius, return_in_celsius)?;
        self.heatpump.delta_t = PythonNumber::float(outlet_in_celsius - return_in_celsius);
        Ok(HeatPumpOperation::cooling(
            conditions,
            &CoolingPoint {
                thermal_power_in_watt,
                electrical_power_cooling_in_watt: 0.0,
                electrical_power_brine_pump_in_watt: self.electrical_input_power_brine_pump_in_watt,
                cop: 0.0,
                eer: 1.0,
                outlet_temperature_in_celsius: outlet_in_celsius,
                mass_flow_in_kg_per_second,
            },
        ))
    }

    /// An active cooling step: hplib's flow and outlet in cooling mode, the electricity at its EER.
    fn active_cooling(&mut self, conditions: &StepConditions) -> Result<HeatPumpOperation, Refusal> {
        self.heatpump.delta_t = PythonNumber::float(NOMINAL_LIFT_IN_KELVIN);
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
            &CoolingPoint {
                thermal_power_in_watt,
                electrical_power_cooling_in_watt,
                electrical_power_brine_pump_in_watt: self.electrical_input_power_brine_pump_in_watt,
                cop: results.cop,
                eer: results.eer,
                outlet_temperature_in_celsius: results.outlet_temperature_in_celsius,
                mass_flow_in_kg_per_second: results.mass_flow_in_kg_per_second,
            },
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
        let lower_index =
            py_floor(py_round(return_temperature_in_celsius * cells_per_kelvin, GRID_INDEX_ROUNDING_DECIMALS));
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
        let source_on_grid_in_celsius = py_round(conditions.source_temperature_in_celsius, HPLIB_GRID_DECIMALS);
        let return_on_grid_in_celsius = py_round(return_temperature_in_celsius, HPLIB_GRID_DECIMALS);
        let ambient_on_grid_in_celsius = py_round(conditions.ambient_temperature_in_celsius, HPLIB_GRID_DECIMALS);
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
        outputs: &mut Outputs,
        conditions: &StepConditions,
        operation: &HeatPumpOperation,
        control: &ModeTrack,
        published: &ModeTrack,
    ) -> Result<(), Refusal> {
        let totals = stepped_energy_totals(operation, &self.state.current, self.seconds_per_timestep);
        let counters = switch_counters(published.on_off, &self.state.current);
        if let Some(primary) = self.primary_outputs {
            self.publish_primary_side(outputs, primary, published.on_off, conditions, operation)?;
        }
        outputs.set(self.outputs.p_th_space_heating, operation.thermal_power_space_heating_in_watt);
        outputs.set(self.outputs.p_th_tot, operation.total_thermal_power_in_watt());
        outputs.set(self.outputs.p_el_space_heating, operation.electrical_power_space_heating_in_watt);
        outputs.set(self.outputs.p_el_cooling, operation.electrical_power_cooling_in_watt);
        outputs.set(self.outputs.p_el_brine_pump, operation.electrical_power_brine_pump_in_watt);
        outputs.set(self.outputs.p_el_heating_rod, operation.electrical_power_heating_rod_in_watt);
        outputs.set(self.outputs.p_el_tot, operation.total_electrical_power_in_watt());
        outputs.set(self.outputs.cop, operation.cop);
        outputs.set(self.outputs.eer, operation.eer);
        outputs.set(self.outputs.heatpump_state, published.on_off);
        outputs.set(self.outputs.t_in_space_heating, conditions.space_heating_return_temperature_in_celsius);
        outputs.set(self.outputs.t_out_space_heating, operation.outlet_temperature_space_heating_in_celsius);
        outputs.set(self.outputs.m_dot_space_heating, operation.mass_flow_space_heating_in_kg_per_second);
        outputs.set(self.outputs.time_on_heating, published.timers.time_on_heating_in_seconds as f64);
        outputs.set(self.outputs.time_on_cooling, published.timers.time_on_cooling_in_seconds as f64);
        outputs.set(self.outputs.time_off, published.timers.time_off_in_seconds as f64);
        outputs.set(self.outputs.thermal_power_from_environment, operation.thermal_power_from_environment_in_watt());
        outputs.set(self.outputs.heat_from_ambient, operation.heat_from_ambient_in_watt());
        outputs.set(self.outputs.heat_to_ambient, operation.heat_to_ambient_in_watt());
        outputs.set(self.outputs.electricity_lost, operation.electricity_lost_in_watt());
        outputs.set(
            self.outputs.thermal_power_delivered_for_space_heating,
            py_max(operation.thermal_power_space_heating_in_watt, 0.0),
        );
        outputs.set(
            self.outputs.thermal_power_drawn_for_cooling,
            py_max(-operation.thermal_power_space_heating_in_watt, 0.0),
        );
        outputs.set(self.outputs.thermal_energy_hp_tot, totals.thermal_total_in_watt_hour);
        outputs.set(self.outputs.thermal_energy_hp_space_heating, totals.thermal_space_heating_in_watt_hour);
        outputs.set(self.outputs.electrical_energy_hp_tot, totals.electrical_total_in_watt_hour);
        outputs.set(self.outputs.electrical_energy_hp_space_heating, totals.electrical_space_heating_in_watt_hour);
        outputs.set(self.outputs.cumulative_hp_thermal_energy_tot, totals.cumulative_thermal_total_in_watt_hour);
        outputs.set(
            self.outputs.cumulative_hp_thermal_energy_space_heating,
            totals.cumulative_thermal_space_heating_in_watt_hour,
        );
        outputs.set(self.outputs.cumulative_hp_electrical_energy_tot, totals.cumulative_electrical_total_in_watt_hour);
        outputs.set(
            self.outputs.cumulative_hp_electrical_energy_space_heating,
            totals.cumulative_electrical_space_heating_in_watt_hour,
        );
        outputs.set(self.outputs.counter_on_off, counters.on_off as f64);
        outputs.set(self.outputs.delta_t_hp_secondary_side, self.heatpump.delta_t.value);
        if let Some(dhw) = self.dhw_outputs {
            publish_hot_water(outputs, dhw, conditions, operation, &totals, &counters);
        }
        self.commit_step(control, published, &totals, &counters);
        Ok(())
    }

    /// Store the step's mode tracks, totals, counters and lift as the state the next step starts from.
    fn commit_step(
        &mut self,
        control: &ModeTrack,
        published: &ModeTrack,
        totals: &HeatPumpEnergyTotals,
        counters: &HeatPumpSwitchCounters,
    ) {
        self.state.current.time_on_heating = control.timers.time_on_heating_in_seconds;
        self.state.current.time_on_cooling = control.timers.time_on_cooling_in_seconds;
        self.state.current.time_off = control.timers.time_off_in_seconds;
        self.state.current.on_off_previous = control.on_off;
        self.state.current.published_time_on_heating = published.timers.time_on_heating_in_seconds;
        self.state.current.published_time_off = published.timers.time_off_in_seconds;
        self.state.current.published_on_off_previous = published.on_off;
        self.state.current.cumulative_thermal_energy_tot_in_watt_hour = totals.cumulative_thermal_total_in_watt_hour;
        self.state.current.cumulative_thermal_energy_space_heating_in_watt_hour =
            totals.cumulative_thermal_space_heating_in_watt_hour;
        self.state.current.cumulative_thermal_energy_dhw_in_watt_hour =
            totals.cumulative_thermal_hot_water_in_watt_hour;
        self.state.current.cumulative_electrical_energy_tot_in_watt_hour =
            totals.cumulative_electrical_total_in_watt_hour;
        self.state.current.cumulative_electrical_energy_space_heating_in_watt_hour =
            totals.cumulative_electrical_space_heating_in_watt_hour;
        self.state.current.cumulative_electrical_energy_dhw_in_watt_hour =
            totals.cumulative_electrical_hot_water_in_watt_hour;
        self.state.current.counter_switch_space_heating = counters.space_heating;
        self.state.current.counter_switch_dhw = counters.hot_water;
        self.state.current.counter_onoff = counters.on_off;
        self.state.current.delta_t_secondary_side = self.heatpump.delta_t.value;
    }

    /// Publish the brine or water source circuit of a machine with a primary circuit of its own.
    fn publish_primary_side(
        &mut self,
        outputs: &mut Outputs,
        primary: HeatPumpPrimaryOutputs,
        on_off: f64,
        conditions: &StepConditions,
        operation: &HeatPumpOperation,
    ) -> Result<(), Refusal> {
        let Some(specific_heat_capacity_of_primary_fluid) = self.specific_heat_capacity_of_primary_fluid else {
            return Err(Refusal::value_error("specific heat capacity on primary side has to be a value not none!"));
        };
        let mut temperature_difference_primary_side = PRIMARY_SIDE_TEMPERATURE_DIFFERENCE_IN_KELVIN;
        let mut m_dot_water_primary = operation.thermal_power_from_environment_in_watt()
            / (specific_heat_capacity_of_primary_fluid * temperature_difference_primary_side);
        if on_off == 0.0 {
            temperature_difference_primary_side = 0.0;
            m_dot_water_primary = 0.0;
        }
        let t_out_primary = conditions.source_temperature_in_celsius - temperature_difference_primary_side;
        self.state.current.delta_t_primary_side = temperature_difference_primary_side;
        outputs.set(primary.m_dot_water_primary, m_dot_water_primary);
        outputs.set(primary.temp_brine_primary_side_in, conditions.source_temperature_in_celsius);
        outputs.set(primary.temp_brine_primary_side_out, t_out_primary);
        outputs.set(primary.temperature_difference_primary_side, temperature_difference_primary_side);
        Ok(())
    }
}

/// Publish the hot-water circuit's powers, temperatures, flow, energies and switch counters.
fn publish_hot_water(
    outputs: &mut Outputs,
    dhw: HeatPumpDhwOutputs,
    conditions: &StepConditions,
    operation: &HeatPumpOperation,
    totals: &HeatPumpEnergyTotals,
    counters: &HeatPumpSwitchCounters,
) {
    outputs.set(dhw.p_th_dhw, operation.thermal_power_hot_water_in_watt);
    outputs.set(dhw.p_el_dhw, operation.electrical_power_hot_water_in_watt);
    outputs.set(dhw.t_in_dhw, conditions.hot_water_return_temperature_in_celsius);
    outputs.set(dhw.t_out_dhw, operation.outlet_temperature_hot_water_in_celsius);
    outputs.set(dhw.m_dot_dhw, operation.mass_flow_hot_water_in_kg_per_second);
    outputs.set(dhw.thermal_energy_hp_dhw, totals.thermal_hot_water_in_watt_hour);
    outputs.set(dhw.electrical_energy_hp_dhw, totals.electrical_hot_water_in_watt_hour);
    outputs.set(dhw.cumulative_hp_thermal_energy_dhw, totals.cumulative_thermal_hot_water_in_watt_hour);
    outputs.set(dhw.cumulative_hp_electrical_energy_dhw, totals.cumulative_electrical_hot_water_in_watt_hour);
    outputs.set(dhw.counter_switch_dhw, counters.hot_water as f64);
    outputs.set(dhw.counter_switch_space_heating, counters.space_heating as f64);
}

/// The operating signal after the heat pump's minimum running and idle times, in cycling mode.
pub fn on_off_after_minimum_times(
    on_off: f64,
    on_off_previous: f64,
    timers: &RunTimers,
    minimum_running_time_in_seconds: f64,
    minimum_idle_time_in_seconds: f64,
) -> f64 {
    if on_off_previous == 1.0 && (timers.time_on_heating_in_seconds as f64) < minimum_running_time_in_seconds {
        if on_off == 0.0 {
            return 1.0;
        }
    } else if on_off_previous == 2.0 && (timers.time_on_heating_in_seconds as f64) < minimum_running_time_in_seconds {
        if on_off == 0.0 {
            return 2.0;
        }
    } else if on_off_previous == -1.0 && (timers.time_on_cooling_in_seconds as f64) < minimum_running_time_in_seconds {
        return -1.0;
    } else if on_off_previous == 0.0 && (timers.time_off_in_seconds as f64) < minimum_idle_time_in_seconds {
        return 0.0;
    }
    on_off
}

/// The heating, cooling and off timers after a step in a mode.
pub fn advanced_run_timers(on_off: f64, timers: &RunTimers, seconds_per_timestep: i64) -> Result<RunTimers, Refusal> {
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
    Err(Refusal::value_error("Unknown mode for Advanced HPLib On_Off."))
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
            py_float_repr(full_load_electrical_power_in_watt),
            py_float_repr(minimum_thermal_power_in_watt)
        )));
    }
    if full_load_thermal_power_in_watt <= 0.0 {
        return Ok(full_load_electrical_power_in_watt);
    }
    let share_of_full_load = py_min(1.0, minimum_thermal_power_in_watt / full_load_thermal_power_in_watt);
    Ok(share_of_full_load * full_load_electrical_power_in_watt)
}

/// The electricity an actively cooling heat pump draws for the heat its circuit removes, in W.
pub fn active_cooling_electrical_power_in_watt(thermal_power_in_watt: f64, eer: f64) -> Result<f64, Refusal> {
    if eer.is_nan() || eer <= 0.0 {
        return Err(Refusal::value_error(format!(
            "An actively cooling heat pump needs an energy efficiency ratio above 0 to book its electricity, got \
             {} for a thermal power of {} W.",
            py_float_repr(eer),
            py_float_repr(thermal_power_in_watt)
        )));
    }
    Ok(-thermal_power_in_watt / eer)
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
    let thermal_power_at_lift_in_watt =
        design_mass_flow_in_kg_per_second * hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K * lift_in_kelvin;
    let target_power_in_watt = if thermal_power_at_lift_in_watt <= minimal_thermal_power_in_watt {
        minimal_thermal_power_in_watt
    } else {
        thermal_power_at_lift_in_watt
    };
    let target_power_in_watt =
        target_power_in_watt * (1.0 - (-time_on_heating_in_seconds / START_UP_TIME_CONSTANT_IN_SECONDS).exp());
    let supply_temperature_in_celsius = if design_mass_flow_in_kg_per_second <= 0.0 {
        return_temperature_in_celsius
    } else {
        return_temperature_in_celsius
            + target_power_in_watt / (design_mass_flow_in_kg_per_second * hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K)
    };
    (design_mass_flow_in_kg_per_second, supply_temperature_in_celsius)
}

/// The step's thermal and electrical energies in Wh and the running totals after the step.
pub fn stepped_energy_totals(
    operation: &HeatPumpOperation,
    state: &HeatPumpState,
    seconds_per_timestep: i64,
) -> HeatPumpEnergyTotals {
    let seconds_per_hour = hydronics::JOULES_PER_WATT_HOUR;
    let step = seconds_per_timestep as f64;
    let thermal_total_in_watt_hour = operation.total_thermal_power_in_watt() * step / seconds_per_hour;
    let thermal_space_heating_in_watt_hour = operation.thermal_power_space_heating_in_watt * step / seconds_per_hour;
    let thermal_hot_water_in_watt_hour = operation.thermal_power_hot_water_in_watt * step / seconds_per_hour;
    let electrical_total_in_watt_hour = operation.total_electrical_power_in_watt() * step / seconds_per_hour;
    let electrical_space_heating_in_watt_hour =
        operation.electrical_power_space_heating_in_watt * step / seconds_per_hour;
    let electrical_hot_water_in_watt_hour = operation.electrical_power_hot_water_in_watt * step / seconds_per_hour;
    HeatPumpEnergyTotals {
        thermal_total_in_watt_hour,
        thermal_space_heating_in_watt_hour,
        thermal_hot_water_in_watt_hour,
        electrical_total_in_watt_hour,
        electrical_space_heating_in_watt_hour,
        electrical_hot_water_in_watt_hour,
        cumulative_thermal_total_in_watt_hour: state.cumulative_thermal_energy_tot_in_watt_hour
            + thermal_total_in_watt_hour.abs(),
        cumulative_thermal_space_heating_in_watt_hour: state.cumulative_thermal_energy_space_heating_in_watt_hour
            + thermal_space_heating_in_watt_hour.abs(),
        cumulative_thermal_hot_water_in_watt_hour: state.cumulative_thermal_energy_dhw_in_watt_hour
            + thermal_hot_water_in_watt_hour.abs(),
        cumulative_electrical_total_in_watt_hour: state.cumulative_electrical_energy_tot_in_watt_hour
            + electrical_total_in_watt_hour.abs(),
        cumulative_electrical_space_heating_in_watt_hour: state.cumulative_electrical_energy_space_heating_in_watt_hour
            + electrical_space_heating_in_watt_hour.abs(),
        cumulative_electrical_hot_water_in_watt_hour: state.cumulative_electrical_energy_dhw_in_watt_hour
            + electrical_hot_water_in_watt_hour.abs(),
    }
}

/// The space-heating, hot-water and on/off switch counters after a step, on the published track.
pub fn switch_counters(on_off: f64, state: &HeatPumpState) -> HeatPumpSwitchCounters {
    let previous = state.published_on_off_previous;
    HeatPumpSwitchCounters {
        space_heating: state.counter_switch_space_heating + i64::from(previous != on_off && on_off == 1.0),
        hot_water: state.counter_switch_dhw + i64::from(previous != on_off && on_off == 2.0),
        on_off: state.counter_onoff + i64::from(previous == 0.0 && on_off != 0.0),
    }
}

/// A part-load ratio after checking that it lies from 0 to 1.
fn validated_ratio(value: f64, name: &str) -> Result<f64, Refusal> {
    if value.is_nan() || value < 0.0 || value > 1.0 {
        return Err(Refusal::value_error(format!(
            "{name}: a part-load ratio is a fraction from 0 to 1, not {}.",
            py_float_repr(value)
        )));
    }
    Ok(value)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::carnot_cop::SourceType;
    use crate::seasonal_cop::{SCOP_ANCHOR_W35_IN_CELSIUS, SCOP_ANCHOR_W55_IN_CELSIUS};
    use serde_json::{json, Value};

    /// A whole hand-over of the example's Generic air/water machine.
    const EXAMPLE: &str = include_str!("../tests/data/handover_example.json");

    /// A whole hand-over of a Generic brine/water machine in series, calibrated to a stated SCOP pair.
    const BRINE_SCOP: &str = include_str!("../tests/data/handover_brine_scop.json");

    /// The first row of a named air/water model, as bits Python's `get_parameters(model)` reads.
    const NAMED_AIR_PARAMETERS: &[(&str, Option<u64>)] = &[
        ("Group", Some(0x3ff0000000000000)),
        ("p1_P_el_h [1/°C]", Some(0x406fe5511de75ee8)),
        ("p1_COP [-]", Some(0xc0442e2b6f821825)),
        ("P_el_h_ref [W]", Some(0x40a6640000000000)),
        ("P_th_h_ref [W]", Some(0x40b1940000000000)),
        ("COP_ref", Some(0x3ff91eb851eb851f)),
        ("P_th_c_ref [W]", Some(0x40b3ce0000000000)),
        ("EER_ref", None),
        ("P_el_c_ref [W]", Some(0x409b39127966ed86)),
        ("p1_EER [-]", Some(0x4042b245f59e6e74)),
    ];

    /// The first row of a named on/off brine/water model, with the NaNs of its empty cooling cells.
    const NAMED_ONOFF_PARAMETERS: &[(&str, Option<u64>)] = &[
        ("Group", Some(0x4014000000000000)),
        ("p1_P_el_h [1/°C]", Some(0xbf91cf6ff9ce1289)),
        ("p1_COP [-]", Some(0x3fbb6654803ff9c9)),
        ("P_el_h_ref [W]", Some(0x40a7840000000000)),
        ("P_th_h_ref [W]", Some(0x40c22a0000000000)),
        ("COP_ref", Some(0x4008b851eb851eb8)),
        ("P_th_c_ref [W]", None),
        ("EER_ref", None),
        ("P_el_c_ref [W]", None),
        ("p1_EER [-]", None),
    ];

    /// The example configuration's hplib fields, as bits Python computed from the same hand-over.
    const EXAMPLE_PARAMETERS: &[(&str, Option<u64>)] = &[
        ("Group", Some(0x3ff0000000000000)),
        ("p1_P_el_h [1/°C]", Some(0x40504fffb8c761af)),
        ("p2_P_el_h [1/°C]", Some(0x3f87467f02a921b3)),
        ("p3_P_el_h [-]", Some(0x3fa81143a2e29ef4)),
        ("p4_P_el_h [1/°C]", Some(0xc050532832e0ae88)),
        ("p1_COP [-]", Some(0x40472ff3d7d64b33)),
        ("p2_COP [-]", Some(0xbfb66ac5112b9199)),
        ("p3_COP [-]", Some(0x401c2e86916b58e6)),
        ("p4_COP [-]", Some(0xc0471c3bf1ffc2a1)),
        ("P_el_h_ref [W]", Some(0x40b5dc7d943df9b7)),
        ("P_th_h_ref [W]", Some(0x40bee7508cd1dadc)),
        ("COP_ref", Some(0x3ff69e30b2284b00)),
        ("P_th_c_ref [W]", Some(0x40c88d6b0c615804)),
        ("EER_ref", Some(0x400a39af7f2dc500)),
        ("p1_EER [-]", Some(0xc02a6b7182511cc2)),
        ("p2_EER [-]", Some(0x3fb099584996f7e8)),
        ("p3_EER [-]", Some(0x40270a43eb6010e8)),
        ("p4_EER [-]", Some(0x4029ec3ca07fe320)),
        ("p1_P_el_c [1/°C]", Some(0x405166705b5cda80)),
        ("p2_P_el_c [1/°C]", Some(0xbf82db98393857d5)),
        ("p3_P_el_c [-]", Some(0xbff5e5f0ecd4fb98)),
        ("p4_P_el_c [1/°C]", Some(0xc05162186e1af3e7)),
        ("P_el_c_ref [W]", Some(0x40adf56e3e740f8e)),
    ];

    /// The brine/water configuration's hplib fields, as bits Python computed from the same hand-over.
    const BRINE_PARAMETERS: &[(&str, Option<u64>)] = &[
        ("Group", Some(0x4000000000000000)),
        ("p1_P_el_h [1/°C]", Some(0xbf8ab2d7f2205fb7)),
        ("p2_P_el_h [1/°C]", Some(0x3f8ab2d7d61a350b)),
        ("p3_P_el_h [-]", Some(0x3fb1dfcb242c785b)),
        ("p4_P_el_h [1/°C]", Some(0xbfa17ca67dfc0994)),
        ("p1_COP [-]", Some(0x3fb93b87ab452906)),
        ("p2_COP [-]", Some(0xbfb93b87aee554c0)),
        ("p3_COP [-]", Some(0x40203eace6a3a49e)),
        ("p4_COP [-]", Some(0xbf1ca7f4a0bdf977)),
        ("P_el_h_ref [W]", Some(0x40af669b0ec25e1a)),
        ("P_th_h_ref [W]", Some(0x40c7889203309039)),
        ("COP_ref", Some(0x4007fb884dbab324)),
        ("P_th_c_ref [W]", None),
        ("EER_ref", None),
        ("p1_EER [-]", None),
        ("p2_EER [-]", None),
        ("p3_EER [-]", None),
        ("p4_EER [-]", None),
        ("p1_P_el_c [1/°C]", None),
        ("p2_P_el_c [1/°C]", None),
        ("p3_P_el_c [-]", None),
        ("p4_P_el_c [1/°C]", None),
        ("P_el_c_ref [W]", None),
    ];

    /// A hand-over with configuration fields replaced, otherwise of the recorded shape.
    fn handover_with(base: &str, changes: Vec<(&'static str, Value)>) -> Handover {
        let mut document: Value = serde_json::from_str(base).expect("the whole hand-over parses");
        for (field, value) in changes {
            document["config"][field] = value;
        }
        Handover::parse(&document.to_string()).expect("the changed hand-over parses")
    }

    /// A refusal of a changed configuration, checked against the Python exception's class.
    fn refuse(base: &str, changes: Vec<(&'static str, Value)>, class_name: &str) -> Refusal {
        let handover = handover_with(base, changes);
        let error = HeatPumpTwin::from_handover(&handover).expect_err("the configuration is refused");
        assert_eq!(error.class_name, class_name, "{error}");
        error
    }

    /// Check every hplib field of a constructed machine against Python's bits; `None` stands for a NaN.
    fn assert_parameters(twin: &HeatPumpTwin, expected: &[(&str, Option<u64>)]) {
        for (field, bits) in expected {
            let actual = twin.heatpump.params.field(field).unwrap_or_else(|| panic!("no field {field}"));
            match bits {
                Some(bits) => assert_eq!(actual.to_bits(), *bits, "{field}"),
                None => assert!(actual.is_nan(), "{field} should be a NaN, got {actual}"),
            }
        }
    }

    /// Check one derived float against the bits Python computed for it.
    fn assert_bits(actual: f64, expected: u64, label: &str) {
        assert_eq!(actual.to_bits(), expected, "{label}");
    }

    fn example_twin() -> HeatPumpTwin {
        let handover = Handover::parse(EXAMPLE).expect("the example hand-over parses");
        HeatPumpTwin::from_handover(&handover).expect("the example twin builds")
    }

    fn brine_scop_twin() -> HeatPumpTwin {
        let handover = Handover::parse(BRINE_SCOP).expect("the brine hand-over parses");
        HeatPumpTwin::from_handover(&handover).expect("the brine twin builds")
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

    /// The example's whole hand-over derives exactly the values Python's `__init__` computed for it.
    #[test]
    fn the_example_configuration_derives_python_values() {
        let twin = example_twin();
        assert_parameters(&twin, EXAMPLE_PARAMETERS);
        assert_eq!(twin.heatpump.source_type, SourceType::Air);
        assert_eq!(twin.heatpump.delta_t, PythonNumber::int(5));
        assert_bits(twin.heatpump.params.cp, 0x40b0680000000000, "cp");
        assert_bits(twin.m_dot_ref.expect("a nominal flow"), 0x3fd54fdf3b645a1d, "m_dot_ref");
        assert_bits(twin.fixed_flow_design_flow.expect("a pump"), 0x3fd54fdf3b645a1d, "fixed flow");
        assert_bits(twin.electrical_input_power_brine_pump_in_watt, 0x0, "brine pump");
        assert_bits(twin.specific_heat_capacity_of_primary_fluid.expect("a heat capacity"), 0x0, "primary cp");
        assert_bits(twin.rod_rated_electrical_power_in_watt, 0x40be64c0902de00e, "rod rating");
        assert_bits(twin.scop_calibration.factor(35.0), 0x3ff0000000000000, "an uncalibrated factor");
        assert_eq!(twin.seconds_per_timestep, 900);
        assert_eq!(twin.state.current, initial_state());
        assert!(twin.parallel_storage);
        assert!(twin.primary_outputs.is_none());
        assert!(twin.space_heating_set_temperature.is_none());
    }

    /// A second configuration exercises a brine fit, a series storage, primary ports and a solved SCOP pair.
    #[test]
    fn a_brine_machine_derives_its_fit_and_scop_factors() {
        let twin = brine_scop_twin();
        assert_parameters(&twin, BRINE_PARAMETERS);
        assert_eq!(twin.heatpump.source_type, SourceType::Brine);
        assert_eq!(twin.heatpump.delta_t, PythonNumber::int(5));
        assert_bits(twin.heatpump.params.cp, 0x40b0680000000000, "cp");
        assert_bits(twin.m_dot_ref.expect("a nominal flow"), 0x3fd54fdf3b645a1d, "m_dot_ref");
        assert_bits(twin.fixed_flow_design_flow.expect("a pump"), 0x3fd54fdf3b645a1d, "fixed flow");
        assert_bits(twin.electrical_input_power_brine_pump_in_watt, 0x4062c00000000000, "brine pump");
        assert_bits(
            twin.specific_heat_capacity_of_primary_fluid.expect("a heat capacity"),
            0x40af11999999999a,
            "primary cp",
        );
        assert_bits(twin.rod_rated_electrical_power_in_watt, 0x40c1940000000000, "rod rating");
        assert_bits(twin.scop_calibration.factor(SCOP_ANCHOR_W35_IN_CELSIUS), 0x3feba6114037a079, "W35 factor");
        assert_bits(twin.scop_calibration.factor(SCOP_ANCHOR_W55_IN_CELSIUS), 0x3fe7c0a29fd09505, "W55 factor");
        assert_eq!(twin.seconds_per_timestep, 900);
        assert_eq!(twin.state.current, initial_state());
        assert!(!twin.parallel_storage);
        assert!(twin.primary_outputs.is_some());
        assert!(twin.space_heating_set_temperature.is_some());
    }

    /// A named model reads its database row instead of fitting a generic one, including its cooling NaNs.
    #[test]
    fn named_models_derive_their_database_rows() {
        let air = handover_with(EXAMPLE, vec![("model", json!("i-SHWAK V4 06"))]);
        let air_twin = HeatPumpTwin::from_handover(&air).expect("the named air machine builds");
        assert_parameters(&air_twin, NAMED_AIR_PARAMETERS);
        assert_eq!(air_twin.heatpump.source_type, SourceType::Air);
        assert!(air_twin.primary_outputs.is_none());
        let brine = handover_with(
            BRINE_SCOP,
            vec![
                ("model", json!("Bosch Compress 6000 10 LW")),
                ("standardized_scop_en14825_w35", Value::Null),
                ("standardized_scop_en14825_w55", Value::Null),
            ],
        );
        let brine_twin = HeatPumpTwin::from_handover(&brine).expect("the named brine machine builds");
        assert_parameters(&brine_twin, NAMED_ONOFF_PARAMETERS);
        assert_eq!(brine_twin.heatpump.source_type, SourceType::Brine);
        assert!(brine_twin.primary_outputs.is_some());
        assert_bits(brine_twin.scop_calibration.factor(35.0), 0x3ff0000000000000, "an uncalibrated factor");
    }

    /// Every check of `__init__` before the hplib group's source checks refuses with Python's exception class.
    #[test]
    fn the_constructors_configuration_checks_refuse_with_python_classes() {
        for power in [json!(0.5), json!(0.0), json!(-1.0), Value::Null] {
            refuse(EXAMPLE, vec![("set_thermal_output_power_in_watt", power)], "ValueError");
        }
        refuse(EXAMPLE, vec![("heating_reference_temperature_in_celsius", Value::Null)], "ValueError");
        refuse(EXAMPLE, vec![("flow_temperature_in_celsius", Value::Null)], "ValueError");
        refuse(EXAMPLE, vec![("massflow_nominal_secondary_side_in_kg_per_s", json!(-1.0))], "ValueError");
        refuse(EXAMPLE, vec![("massflow_nominal_secondary_side_in_kg_per_s", Value::Null)], "ValueError");
        for position in ["SERIES", "NO_STORAGE"] {
            refuse(
                EXAMPLE,
                vec![
                    ("position_hot_water_storage_in_system", json!(position)),
                    ("massflow_nominal_secondary_side_in_kg_per_s", json!(0.0)),
                ],
                "ValueError",
            );
        }
        refuse(EXAMPLE, vec![("minimum_running_time_in_seconds", json!(-1.0))], "ValueError");
        refuse(EXAMPLE, vec![("minimum_idle_time_in_seconds", json!(-1.0))], "ValueError");
        refuse(EXAMPLE, vec![("heating_rod_rated_electrical_power_in_watt", json!(-1.0))], "ValueError");
        refuse(EXAMPLE, vec![("heating_rod_rated_electrical_power_in_watt", Value::Null)], "ValueError");
        refuse(EXAMPLE, vec![("position_hot_water_storage_in_system", json!("UNKNOWN"))], "ValueError");
        refuse(EXAMPLE, vec![("model", json!("NoSuchModel"))], "IndexError");
        refuse(EXAMPLE, vec![("group_id", json!(7))], "IndexError");
        let low_cop = refuse(
            EXAMPLE,
            vec![("heating_reference_temperature_in_celsius", json!(-30)), ("flow_temperature_in_celsius", json!(20))],
            "ValueError",
        );
        assert_eq!(low_cop.message, "COP too low! Increase t_in or decrease t_out.");
        assert_eq!(python_int(f64::NAN, "a temperature").expect_err("NaN").class_name, "ValueError");
        assert_eq!(python_int(f64::INFINITY, "a temperature").expect_err("infinity").class_name, "OverflowError");
    }

    /// Every source mismatch the constructor names refuses with Python's `KeyError`, in all three group families.
    #[test]
    fn heat_source_mismatches_refuse_with_key_error() {
        refuse(EXAMPLE, vec![("fluid_primary_side", json!("brine"))], "KeyError");
        refuse(EXAMPLE, vec![("passive_cooling_with_brine", json!(true))], "KeyError");
        refuse(EXAMPLE, vec![("electrical_input_power_brine_pump_in_watt", json!(150.0))], "KeyError");
        refuse(BRINE_SCOP, vec![("fluid_primary_side", json!("air"))], "KeyError");
        refuse(BRINE_SCOP, vec![("specific_heat_capacity_of_primary_fluid", json!(0.0))], "KeyError");
        refuse(BRINE_SCOP, vec![("electrical_input_power_brine_pump_in_watt", Value::Null)], "KeyError");
        let water = vec![
            ("group_id", json!(3)),
            ("fluid_primary_side", json!("water")),
            ("electrical_input_power_brine_pump_in_watt", json!(150.0)),
            ("specific_heat_capacity_of_primary_fluid", json!(3976.8)),
        ];
        let mismatched = water.clone();
        refuse(
            EXAMPLE,
            mismatched
                .into_iter()
                .map(|(name, value)| (name, if name == "fluid_primary_side" { json!("air") } else { value }))
                .collect(),
            "KeyError",
        );
        let no_pump = water
            .into_iter()
            .map(|(name, value)| {
                (name, if name == "electrical_input_power_brine_pump_in_watt" { Value::Null } else { value })
            })
            .collect();
        refuse(EXAMPLE, no_pump, "KeyError");
        refuse(EXAMPLE, vec![("group_id", json!(4)), ("fluid_primary_side", json!("brine"))], "KeyError");
        refuse(
            EXAMPLE,
            vec![
                ("group_id", json!(5)),
                ("fluid_primary_side", json!("brine")),
                ("specific_heat_capacity_of_primary_fluid", json!(0.0)),
                ("electrical_input_power_brine_pump_in_watt", json!(150.0)),
            ],
            "KeyError",
        );
        refuse(EXAMPLE, vec![("group_id", json!(6)), ("fluid_primary_side", json!("water"))], "KeyError");
    }

    /// `calibration_of`'s checks and the wrapped `ScopCalibration.of` refusals carry Python's exception classes.
    #[test]
    fn scop_configurations_refuse_with_python_classes() {
        refuse(EXAMPLE, vec![("standardized_scop_en14825_w35", json!(1.0))], "ValueError");
        refuse(EXAMPLE, vec![("standardized_scop_en14825_w35", json!(10.1))], "ValueError");
        refuse(
            EXAMPLE,
            vec![("standardized_scop_en14825_w35", json!(3.0)), ("standardized_scop_en14825_w55", json!(4.0))],
            "ConfigurationRefusedError",
        );
        refuse(
            EXAMPLE,
            vec![
                ("group_id", json!(3)),
                ("fluid_primary_side", json!("water")),
                ("electrical_input_power_brine_pump_in_watt", json!(150.0)),
                ("standardized_scop_en14825_w35", json!(4.1)),
            ],
            "ValueError",
        );
        refuse(
            EXAMPLE,
            vec![("standardized_scop_en14825_w35", json!(4.1)), ("standardized_scop_en14825_w55", json!(1.01))],
            "ValueError",
        );
    }

    /// The solve's five unreachable branches, reached directly with targets outside a configuration's SCOP range.
    #[test]
    fn every_unreachable_scop_branch_refuses_with_value_error() {
        let heatpump = example_twin().heatpump.clone();
        let targets = [
            (Some(0.5), None),
            (Some(5000.0), None),
            (Some(5000.0), Some(4000.0)),
            (Some(2.0), Some(1000.0)),
            (Some(1.01), Some(1.001)),
        ];
        for (w35, w55) in targets {
            let error = ScopCalibration::of(&heatpump, w35, w55, "the Carnot-efficiency COP")
                .expect_err("the stated SCOP cannot be met");
            assert_eq!(error.class_name, "ValueError", "{error}");
        }
    }

    #[test]
    fn the_hplib_cache_ignores_the_minimal_thermal_power() {
        let mut twin = example_twin();
        let conditions = example_conditions();
        let first =
            twin.hplib_result(&conditions, 45.0, 1, HEATING_BUILDING_OPERATION_MODE, 0.0).expect("hplib answers");
        let second =
            twin.hplib_result(&conditions, 45.0, 1, HEATING_BUILDING_OPERATION_MODE, 15000.0).expect("hplib answers");
        assert_eq!(first, second, "the cached answer is the one computed first");
        assert_eq!(twin.calculation_cache.len(), 1);
        // A fresh twin asks hplib with the minimal thermal power and books the raised capacity.
        let mut other = example_twin();
        let with_minimum =
            other.hplib_result(&conditions, 45.0, 1, HEATING_BUILDING_OPERATION_MODE, 15000.0).expect("hplib answers");
        // The compressor is raised towards the minimum power, as far as its maximum allows.
        assert!(with_minimum.thermal_power_in_watt > first.thermal_power_in_watt);
        assert!(with_minimum.thermal_power_in_watt <= 15000.0);
        assert_ne!(first.thermal_power_in_watt, with_minimum.thermal_power_in_watt);
    }

    #[test]
    fn the_return_temperature_is_interpolated_between_grid_points() {
        let mut twin = example_twin();
        let conditions = example_conditions();
        let lower =
            twin.hplib_result(&conditions, 45.0, 1, HEATING_BUILDING_OPERATION_MODE, 0.0).expect("hplib answers");
        let upper =
            twin.hplib_result(&conditions, 45.1, 1, HEATING_BUILDING_OPERATION_MODE, 0.0).expect("hplib answers");
        let between =
            twin.hplib_result(&conditions, 45.04, 1, HEATING_BUILDING_OPERATION_MODE, 0.0).expect("hplib answers");
        let share = 0.4;
        assert_eq!(
            between.thermal_power_in_watt,
            lower.thermal_power_in_watt + share * (upper.thermal_power_in_watt - lower.thermal_power_in_watt)
        );
        assert_eq!(
            between.outlet_temperature_in_celsius,
            lower.outlet_temperature_in_celsius
                + share * (upper.outlet_temperature_in_celsius - lower.outlet_temperature_in_celsius)
        );
        // Both grid points are cached, and the same return again takes the cache.
        assert_eq!(twin.calculation_cache.len(), 2);
    }

    /// The lift lives on hplib's object, outside the state dataclass: a save or restore that touched it would
    /// change every pass after the first.
    #[test]
    fn save_and_restore_leave_the_lift_alone() {
        let mut twin = example_twin();
        twin.state.current.time_on_heating = 900;
        twin.heatpump.delta_t = PythonNumber::float(4.5);
        twin.save_state();
        twin.state.current.time_on_heating = 1800;
        twin.heatpump.delta_t = PythonNumber::float(3.0);
        twin.restore_state();
        assert_eq!(twin.state.current.time_on_heating, 900);
        assert_eq!(twin.heatpump.delta_t, PythonNumber::float(3.0));
    }

    /// The snapshot must keep Python's kinds: the lift starts as the int 5 and becomes a float once a step sets it.
    #[test]
    fn the_state_paths_hold_pythons_kinds() {
        let mut twin = example_twin();
        let entry = |twin: &HeatPumpTwin, path: &str| {
            twin.get_state().into_iter().find(|(name, _)| name == path).map(|(_, value)| value)
        };
        assert_eq!(entry(&twin, "state.time_on_heating"), Some(StateValue::Int(0)));
        assert_eq!(entry(&twin, "state.on_off_previous"), Some(StateValue::Float(0.0)));
        assert_eq!(entry(&twin, DELTA_T_PATH), Some(StateValue::Int(5)));
        twin.set_state("state.time_on_heating", &StateValue::Int(600)).expect("an int field");
        twin.set_state(DELTA_T_PATH, &StateValue::Float(4.0)).expect("a number");
        twin.set_state("state.unknown_field", &StateValue::Int(1)).expect("ignored");
        assert_eq!(twin.state.current.time_on_heating, 600);
        assert_eq!(twin.heatpump.delta_t, PythonNumber::float(4.0));
    }

    #[test]
    fn mode_timers_grow_and_restart() {
        let timers =
            RunTimers { time_on_heating_in_seconds: 600, time_on_cooling_in_seconds: 0, time_off_in_seconds: 0 };
        assert_eq!(
            advanced_run_timers(1.0, &timers, 60).unwrap(),
            RunTimers { time_on_heating_in_seconds: 660, time_on_cooling_in_seconds: 0, time_off_in_seconds: 0 }
        );
        assert!(advanced_run_timers(0.5, &timers, 60).is_err());
    }

    #[test]
    fn a_minimum_running_time_keeps_the_mode() {
        let timers =
            RunTimers { time_on_heating_in_seconds: 300, time_on_cooling_in_seconds: 0, time_off_in_seconds: 0 };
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
    fn the_start_up_ramp_grows_towards_the_target() {
        let (flow, supply) = fixed_flow_operating_point(0.333, 40.0, 5.0, 1500.0, 600.0);
        assert_eq!(flow, 0.333);
        let target = 0.333 * hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K * 5.0;
        let share = 1.0 - (-600.0_f64 / 360.0).exp();
        assert!((supply - (40.0 + target * share / (0.333 * 4180.0))).abs() < 1e-12);
    }
}
