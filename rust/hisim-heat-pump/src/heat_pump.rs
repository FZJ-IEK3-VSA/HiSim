//! HiSim's `MoreAdvancedHeatPumpHPLib` step in plain Rust, mirroring `heat_pump.py`: the twin of the Python component's `i_save_state`,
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

use hisim_hydronics::engine as hydronics;
use hisim_twin::numbers::{py_float_repr, py_floor, py_max, py_min, py_round};
use hisim_twin::{
    Fields, Handover, InputPort, Memento, Outputs, PythonNumber, Refusal, StateRecord, StateValue, Step, Twin,
};

use crate::backup_rod::{backup_heating_rod_heating, CircuitRequest, CompressorOffer, RodAssistedHeating};
use crate::carnot_cop::{carnot_cop, HeatPump, SourceType};
use crate::hplib::HplibParams;
use crate::hplib_operation::{
    CoolingPoint, HeatPumpEnergyTotals, HeatPumpOperation, HeatPumpSwitchCounters, HplibResult, ModeTrack, RunTimers,
    SpaceHeatingPowerRange, StepConditions,
};
use crate::ports::{HeatPumpDhwInputs, HeatPumpDhwOutputs, HeatPumpInputs, HeatPumpOutputs, HeatPumpPrimaryOutputs};
use crate::seasonal_cop::ScopCalibration;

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

hisim_twin::state_record! {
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

/// The path of hplib's heat pump object in the snapshot: `MoreAdvancedHeatPumpHPLib.heatpump.hplib_heat_pump`.
const HPLIB_HEAT_PUMP_PREFIX: &str = "heatpump.hplib_heat_pump.";

/// The path of hplib's lift in the snapshot, the one state value outside the state dataclass.
const DELTA_T_PATH: &str = "heatpump.hplib_heat_pump.delta_t";

/// The hplib groups whose machine has a source circuit of its own (brine or water), which publishes its outputs.
const GROUPS_WITH_PRIMARY_CIRCUIT: [i64; 4] = [2, 3, 5, 6];

impl Twin for HeatPumpTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let config = &handover.config;
        let attributes = &handover.attributes;
        let group_id = config.i64("group_id")?;
        let with_domestic_hot_water_preparation = config.bool("with_domestic_hot_water_preparation")?;
        let passive_cooling_with_brine = config.bool("passive_cooling_with_brine")?;
        let parallel_storage = config.str("position_hot_water_storage_in_system")? == "PARALLEL";
        Ok(Self {
            passive_cooling_with_brine,
            parallel_storage,
            cycling_mode: config.bool("cycling_mode")?,
            minimum_running_time_in_seconds: config.optional_f64("minimum_running_time_in_seconds")?,
            minimum_idle_time_in_seconds: config.optional_f64("minimum_idle_time_in_seconds")?,
            minimum_thermal_output_power_in_watt: config.f64("minimum_thermal_output_power_in_watt")?,
            maximal_dhw_supply_temperature_in_celsius: config.f64("maximal_dhw_supply_temperature_in_celsius")?,
            m_dot_ref: attributes.optional_f64("m_dot_ref")?,
            fixed_flow_design_flow: optional_object_value(
                attributes,
                "fixed_flow_pump",
                "design_mass_flow_in_kg_per_second",
            )?,
            electrical_input_power_brine_pump_in_watt: attributes.f64("electrical_input_power_brine_pump_in_watt")?,
            specific_heat_capacity_of_primary_fluid: config.optional_f64("specific_heat_capacity_of_primary_fluid")?,
            rod_rated_electrical_power_in_watt: attributes.f64("backup_heating_rod.rated_electrical_power_in_watt")?,
            heatpump: heat_pump_from_handover(handover)?,
            scop_calibration: ScopCalibration::new(scop_calibration_factors(
                &handover.extra.fields("scop_calibration_factors")?,
            )?),
            seconds_per_timestep: handover.seconds_per_timestep,
            state: Memento::from_attributes(handover)?,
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
                .contains(&group_id)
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

/// The machine the hand-over describes: hplib's parameter row, the source type and the lift hplib starts with.
fn heat_pump_from_handover(handover: &Handover) -> Result<HeatPump, Refusal> {
    let attributes = &handover.attributes;
    // hplib's coefficients as its HeatPump holds them after __init__; a column hplib leaves empty is a NaN (null).
    let hplib = |field: &str| attributes.f64_or_nan(&format!("{HPLIB_HEAT_PUMP_PREFIX}{field}"));
    let params = HplibParams {
        group_id: attributes.f64(&format!("{HPLIB_HEAT_PUMP_PREFIX}group_id"))?,
        p1_p_el_h: hplib("p1_p_el_h")?,
        p2_p_el_h: hplib("p2_p_el_h")?,
        p3_p_el_h: hplib("p3_p_el_h")?,
        p4_p_el_h: hplib("p4_p_el_h")?,
        p1_cop: hplib("p1_cop")?,
        p2_cop: hplib("p2_cop")?,
        p3_cop: hplib("p3_cop")?,
        p4_cop: hplib("p4_cop")?,
        p_el_ref: hplib("p_el_ref")?,
        p_th_ref: hplib("p_th_ref")?,
        p1_eer: hplib("p1_eer")?,
        p2_eer: hplib("p2_eer")?,
        p3_eer: hplib("p3_eer")?,
        p4_eer: hplib("p4_eer")?,
        p1_p_el_c: hplib("p1_p_el_c")?,
        p2_p_el_c: hplib("p2_p_el_c")?,
        p3_p_el_c: hplib("p3_p_el_c")?,
        p4_p_el_c: hplib("p4_p_el_c")?,
        p_el_col_ref: hplib("p_el_col_ref")?,
        cp: attributes.f64(&format!("{HPLIB_HEAT_PUMP_PREFIX}cp"))?,
    };
    Ok(HeatPump {
        params,
        source_type: SourceType::of_name(attributes.str("heatpump.source_type")?)?,
        delta_t: PythonNumber::from_attributes(handover, DELTA_T_PATH)?,
    })
}

/// The SCOP calibration factors by application (`W35`, `W55`); empty for a machine without a stated SCOP.
fn scop_calibration_factors(factors: &Fields) -> Result<Vec<(String, f64)>, Refusal> {
    factors.entries().map(|(application, _)| Ok((application.clone(), factors.f64(application)?))).collect()
}

/// A number on an optional sub-object of the component: `Some` under `object.field`, `None` where the snapshot
/// holds the object itself as `null` (Python's `None`).
fn optional_object_value(attributes: &Fields, object: &str, field: &str) -> Result<Option<f64>, Refusal> {
    let path = format!("{object}.{field}");
    if attributes.contains(&path) {
        return attributes.f64(&path).map(Some);
    }
    match attributes.value(object)? {
        serde_json::Value::Null => Ok(None),
        other => Err(Refusal::value_error(format!("The hand-over holds {object} as {other}, without {path}."))),
    }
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

    fn example_twin() -> HeatPumpTwin {
        let handover = Handover::parse(include_str!("../../hisim-twin/tests/handover_example.json"))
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
