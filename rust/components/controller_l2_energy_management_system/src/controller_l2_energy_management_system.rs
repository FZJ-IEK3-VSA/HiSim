//! HiSim's `L2GenericEnergyManagementSystem` as a whole Rust component, in plain Rust, mirroring
//! `hisim/components/controller_l2_energy_management_system.py`.
//!
//! [`EmsTwin`] is built from its interface alone: the realized `EMSConfig`, the run's simulation parameters and its
//! ports as wired. Its constructor does what Python's `__init__` does — hold the configuration, set `state` and
//! `previous_state` to `EMSState()`'s decision and bind the declared ports — and derives what Python's `i_simulate`
//! derives from the grown ports at timestep 0: [`sort_source_weights_and_components`],
//! [`pair_battery_charging_limit_inputs`] and [`pair_heat_pump_information_inputs`]. `i_prepare_simulation` is empty
//! in Python, so it prepares nothing here. A wiring one of those three refuses is carried as a [`Refusal`] and
//! raised where Python raises it, at the first step.
//!
//! One pass sums production and the two consumption channels, hands the surplus to the ranked participants in
//! order, publishes the grid balance and total consumption, and - in an unforced pass of the
//! `optimize_own_consumption` strategy - decides whether to raise the set temperatures. Three numbers run through
//! the participants: the grid balance, the surplus after the battery and the raise's budget. The decision reads
//! only `previous_state`, so every pass of a timestep is a pure function of the saved state and its inputs.
//!
//! Python is the master: every expression keeps its operations in Python's order and uses Python's `sum`,
//! `min` and `max` semantics, so the same inputs give the same bits. A ranked participant's type is a
//! [`ComponentType`]; a type no branch knows writes no signal and leaves the surplus alone as Python does.
//!
//! The class's post-processing half lives here too: the grid-share KPIs of every dispatch output, the ranked
//! participants' priorities, the maintenance OPEX and the CAPEX the shared capex helper costs. The grown ports
//! the KPI lookups read are held in [`KpiWiring`], from the same hand-over the step derives its ranked wiring from.

use hisim_component::loadtypes::{LoadTypes, Units};
use hisim_component::numbers::{py_float_repr, py_max, py_min};
use hisim_component::{
    Component, ComponentInput, Declaration, DynamicInput, DynamicOutput, Fields, Handover, InputPort, InputSource,
    Memento, OutputPort, Outputs, Refusal, SimulationParameters, StateValue, Step,
};
use hisim_postprocessing::{
    CapexComputationHelperFunctions, CapexCostDataClass, ComponentKpis, ComponentRun, KpiEntry, KpiHelperClass,
    KpiSource, KpiTagEnumClass, KpiValue, OpexCostDataClass, OutputColumn,
};

use crate::component;
use crate::dynamic_component::{
    get_all_dynamic_outputs, get_channel_inputs, CONSUMPTION_CONTROLLED_CHANNEL, CONSUMPTION_UNCONTROLLED_CHANNEL,
    ELECTRICITY_TARGET_TAG, HEAT_PUMP_FULL_LOAD_CHANNEL, HEAT_PUMP_MINIMUM_LOAD_CHANNEL, HEAT_PUMP_OWN_NEED_CHANNEL,
    HOT_WATER_OWN_CHARGE_CHANNEL, MONITORED_ONLY_WEIGHT, PRODUCTION_CHANNEL, STORAGE_MAXIMUM_CHARGING_POWER_CHANNEL,
    STORAGE_MINIMUM_CHARGING_POWER_CHANNEL,
};
use crate::dynamic_component::{DynamicInputPort, WiredPorts};
use crate::loadtypes::{participant_of_tag, ComponentType, ParticipantBranches};
use crate::ports::{EmsInputs, EmsOutputs};

/// The half-width of the band around zero surplus within which the manager keeps the previous step's decision, in W.
pub const SURPLUS_HYSTERESIS_BAND_IN_WATT: f64 = 0.01;
/// `size_of_energy_system` of `get_cost_capex`: one energy management system.
const SIZE_OF_ENERGY_SYSTEM: f64 = 1.0;
/// The margin of PV mode's two thresholds around the budget the heat pump's minimum load needs, in W.
pub const PV_MODE_MARGIN_IN_WATT: f64 = 100.0;
/// The only strategy whose step distributes the surplus and decides the raise.
pub const OPTIMIZE_OWN_CONSUMPTION_STRATEGY: &str = "optimize_own_consumption";
/// The flag above which a hot-water charge is the hot-water controller's own need, in
/// `read_heat_pump_own_need_in_watt`.
pub const HOT_WATER_CHARGE_IS_OWN_NEED_THRESHOLD: f64 = 0.5;

hisim_component::state_record! {
    /// `EMSState`: the one decision the manager carries from step to step.
    pub struct EmsState {
        /// Whether the set temperatures are raised at the end of the step.
        set_temperatures_are_raised: bool,
    }
}

/// The four realized fields of Python's `EMSConfig` that `__init__` copies onto the component for the step.
///
/// The configuration's reader has decoded, resolved and validated every field before the hand-over was written, so
/// each field is read as the type the dataclass declares: `strategy` is a string, the three offsets are floats
/// (strict JSON writes a NaN as `null`). The component's own `__init__` checks none of them; `i_prepare_simulation`
/// is empty.
#[derive(Debug, Clone)]
pub struct EmsConfig {
    /// The control strategy; only `optimize_own_consumption` distributes anything.
    pub strategy: String,
    /// The building's set-temperature raise, in K.
    pub building_indoor_temperature_offset_in_kelvin: f64,
    /// The hot-water storage's set-temperature raise, in K.
    pub domestic_hot_water_storage_temperature_offset_value: f64,
    /// The space-heating storage's set-temperature raise, in K.
    pub space_heating_water_storage_temperature_offset_value: f64,
}

impl EmsConfig {
    /// Read the realized configuration in the dataclass's field order, each field as its declared type.
    ///
    /// # Errors
    /// A `ValueError` refusal for a missing or mistyped field.
    pub fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        Ok(Self {
            strategy: fields.str("strategy")?.to_owned(),
            building_indoor_temperature_offset_in_kelvin: fields
                .f64_or_nan("building_indoor_temperature_offset_in_kelvin")?,
            domestic_hot_water_storage_temperature_offset_value: fields
                .f64_or_nan("domestic_hot_water_storage_temperature_offset_value")?,
            space_heating_water_storage_temperature_offset_value: fields
                .f64_or_nan("space_heating_water_storage_temperature_offset_value")?,
        })
    }
}

/// `SurplusAfterParticipants`: what is left of the electricity balance after every ranked participant, in W.
#[derive(Debug, Clone, Copy)]
pub struct SurplusAfterParticipants {
    /// The balance with every participant's realized power, published as the grid balance.
    pub grid_balance_in_watt: f64,
    /// The balance with each battery counted only by the share its charging limits allow.
    pub surplus_after_battery_in_watt: f64,
    /// The surplus with the space-heating heat pump's own need in place of its draw.
    pub raise_budget_in_watt: f64,
}

/// `RaiseDecision`: the raise of one unforced pass and the heat pump's power target, in W.
#[derive(Debug, Clone, Copy)]
pub struct RaiseDecision {
    /// Whether the set temperatures are raised.
    pub set_temperatures_are_raised: bool,
    /// The space-heating heat pump's electrical power target in PV mode, 0 outside it.
    pub power_target_in_watt: f64,
}

/// `BatteryChargingLimitInputs`: one battery's two charging-power inputs for the current step.
#[derive(Debug, Clone, Copy)]
pub struct BatteryChargingLimitInputs {
    /// The largest power the battery can take in the step, in W.
    pub maximum_charging_power_in_watt: InputPort,
    /// The smallest power the battery charges with, in W.
    pub minimum_charging_power_in_watt: InputPort,
}

/// `HeatPumpInformationInputs`: what the manager's PV-mode decision reads about its space-heating heat pump.
#[derive(Debug, Clone, Copy)]
pub struct HeatPumpInformationInputs {
    /// The heat pump's space-heating electricity at full load, in W.
    pub full_load_electrical_power_in_watt: InputPort,
    /// The heat pump's space-heating electricity at its minimum load, in W.
    pub minimum_load_electrical_power_in_watt: InputPort,
    /// The space-heating electricity the controller would run without the raise, in W.
    pub own_need_electrical_power_in_watt: InputPort,
    /// 1 while the hot-water charge is its controller's own need; None without a hot-water participant.
    pub hot_water_charge_is_own_need: Option<InputPort>,
    /// The heat pump's hot-water draw, the ranked hot-water participant's input; None without one.
    pub hot_water_draw_in_watt: Option<InputPort>,
}

/// The keyword-only arguments of `battery_charging_share_in_watt`, in W.
#[derive(Debug, Clone, Copy)]
pub struct BatteryChargingShare {
    /// The surplus offered to the battery, in W.
    pub surplus_in_watt: f64,
    /// The largest power the battery can take in the step, in W.
    pub maximum_charging_power_in_watt: f64,
    /// The smallest power the battery charges with, in W.
    pub minimum_charging_power_in_watt: f64,
}

/// The keyword-only arguments of `raise_budget_after_participant_in_watt`, in W.
#[derive(Debug, Clone, Copy)]
pub struct RaiseBudgetAfterParticipant {
    /// The budget before the participant, in W.
    pub budget_in_watt: f64,
    /// The participant's component type.
    pub component_type: Option<ComponentType>,
    /// The change of the surplus this participant's realized power makes, in W.
    pub realized_change_in_watt: f64,
    /// The heat pump's own need, in W.
    pub heat_pump_own_need_in_watt: f64,
}

/// The keyword-only arguments of `heat_pump_own_need_in_watt`, in W.
#[derive(Debug, Clone, Copy)]
pub struct HeatPumpOwnNeed {
    /// The space-heating electricity the controller would run without the raise, in W.
    pub space_heating_own_need_in_watt: f64,
    /// The heat pump's hot-water draw in this pass, in W.
    pub hot_water_draw_in_watt: f64,
    /// Whether the hot-water controller would run its charge without the raise.
    pub hot_water_charge_is_own_need: bool,
}

/// The keyword-only arguments of `raises_set_temperatures`.
#[derive(Debug, Clone, Copy)]
pub struct RaiseSetTemperatures {
    /// The surplus left after every participant, a battery counted only as a sink, in W.
    pub surplus_after_battery_in_watt: f64,
    /// Whether the set temperatures were raised in the previous step.
    pub raised_in_previous_step: bool,
}

/// The keyword-only arguments of `runs_pv_mode`, in W.
#[derive(Debug, Clone, Copy)]
pub struct PvMode {
    /// The raise's budget, in W.
    pub raise_budget_in_watt: f64,
    /// The heat pump's own need, in W.
    pub own_need_in_watt: f64,
    /// The heat pump's electricity at its minimum load, in W.
    pub minimum_load_electrical_power_in_watt: f64,
    /// Whether PV mode was on in the previous step.
    pub pv_mode_in_previous_step: bool,
}

/// The keyword-only arguments of `pv_mode_power_target_in_watt`, in W.
#[derive(Debug, Clone, Copy)]
pub struct PowerTarget {
    /// The heat pump's own need, in W.
    pub own_need_in_watt: f64,
    /// The raise's budget, in W.
    pub raise_budget_in_watt: f64,
    /// The heat pump's electricity at its minimum load, in W.
    pub minimum_load_electrical_power_in_watt: f64,
    /// The heat pump's electricity at full load, in W.
    pub full_load_electrical_power_in_watt: f64,
}

/// The arguments of `control_electricity_component_iterative` that describe one participant.
#[derive(Debug, Clone, Copy)]
pub struct ParticipantStep {
    /// The surplus left before this participant, in W.
    pub available_surplus_electricity_in_watt: f64,
    /// The participant's component type.
    pub component_type: Option<ComponentType>,
    /// The input measuring the participant's consumption.
    pub current_input: InputPort,
    /// The output carrying the participant's signal.
    pub current_output: OutputPort,
}

/// The arguments of `distribute_available_surplus_electricity_iterative` that describe this pass's surplus.
#[derive(Debug, Clone, Copy)]
pub struct Distribution {
    /// The production minus the uncontrolled consumption, in W.
    pub available_surplus_electricity_in_watt: f64,
    /// The heat pump's own need, in W; 0 without a space-heating heat pump.
    pub heat_pump_own_need_in_watt: f64,
}

/// Python's `sum` of one channel's inputs: an int-zero start, then every value left to right in the given order.
pub(crate) fn py_sum(ports_to_sum: &[InputPort], inputs: &[f64]) -> f64 {
    let mut total = 0.0;
    for port in ports_to_sum {
        total += port.value(inputs);
    }
    total
}

/// `battery_charging_share_in_watt`: the power a battery takes from a surplus, from its limits for the step, in W.
///
/// # Errors
/// A `ValueError` refusal, with Python's spelling of both limits, if either limit is negative.
pub(crate) fn battery_charging_share_in_watt(request: BatteryChargingShare) -> Result<f64, Refusal> {
    if request.maximum_charging_power_in_watt < 0.0 || request.minimum_charging_power_in_watt < 0.0 {
        return Err(Refusal::value_error(format!(
            "A battery's charging limits must not be negative, got a maximum of {} W and a minimum of {} W.",
            py_float_repr(request.maximum_charging_power_in_watt),
            py_float_repr(request.minimum_charging_power_in_watt)
        )));
    }
    if request.surplus_in_watt <= 0.0 {
        return Ok(0.0);
    }
    let share_in_watt = py_min(request.surplus_in_watt, request.maximum_charging_power_in_watt);
    Ok(if share_in_watt > request.minimum_charging_power_in_watt { share_in_watt } else { 0.0 })
}

/// `raise_budget_after_participant_in_watt`: the budget after one participant that is not a battery, in W.
pub(crate) fn raise_budget_after_participant_in_watt(request: RaiseBudgetAfterParticipant) -> f64 {
    if request.component_type.is_space_heating_heat_pump() {
        request.budget_in_watt - request.heat_pump_own_need_in_watt
    } else if request.component_type.is_hot_water_heat_pump() {
        request.budget_in_watt
    } else {
        request.budget_in_watt + request.realized_change_in_watt
    }
}

/// `heat_pump_own_need_in_watt`: the electricity the heat pump draws without the raise, in W.
///
/// # Errors
/// A `ValueError` refusal, with Python's spelling of both powers, if either is negative.
pub(crate) fn heat_pump_own_need_in_watt(request: HeatPumpOwnNeed) -> Result<f64, Refusal> {
    if request.space_heating_own_need_in_watt < 0.0 || request.hot_water_draw_in_watt < 0.0 {
        return Err(Refusal::value_error(format!(
            "The heat pump's own need and hot-water draw must not be negative, got {} W and {} W.",
            py_float_repr(request.space_heating_own_need_in_watt),
            py_float_repr(request.hot_water_draw_in_watt)
        )));
    }
    Ok(if request.hot_water_charge_is_own_need {
        request.hot_water_draw_in_watt
    } else {
        request.space_heating_own_need_in_watt
    })
}

/// `raises_set_temperatures`: the raise without a space-heating heat pump, from the surplus after the battery.
pub(crate) fn raises_set_temperatures(request: RaiseSetTemperatures) -> bool {
    if request.surplus_after_battery_in_watt > SURPLUS_HYSTERESIS_BAND_IN_WATT {
        return true;
    }
    if request.surplus_after_battery_in_watt < -SURPLUS_HYSTERESIS_BAND_IN_WATT {
        return false;
    }
    request.raised_in_previous_step
}

/// `runs_pv_mode`: whether the manager raises the set temperatures, from the raise's budget, in W.
pub(crate) fn runs_pv_mode(request: PvMode) -> bool {
    let extra_in_watt = py_max(request.minimum_load_electrical_power_in_watt - request.own_need_in_watt, 0.0);
    let mut threshold_in_watt = extra_in_watt + PV_MODE_MARGIN_IN_WATT;
    if request.pv_mode_in_previous_step {
        threshold_in_watt = py_max(extra_in_watt - PV_MODE_MARGIN_IN_WATT, SURPLUS_HYSTERESIS_BAND_IN_WATT);
    }
    request.raise_budget_in_watt >= threshold_in_watt
}

/// `pv_mode_power_target_in_watt`: the heat pump's target in PV mode, between its minimum and full load, in W.
///
/// # Errors
/// A `ValueError` refusal, with Python's spelling of both loads, if the minimum load is outside `[0, full load]`.
pub(crate) fn pv_mode_power_target_in_watt(request: PowerTarget) -> Result<f64, Refusal> {
    let minimum = request.minimum_load_electrical_power_in_watt;
    let full = request.full_load_electrical_power_in_watt;
    if !(0.0 <= minimum && minimum <= full) {
        return Err(Refusal::value_error(format!(
            "The heat pump's minimum-load electricity must lie between 0 W and its full-load electricity, got {} W and {} W.",
            py_float_repr(minimum),
            py_float_repr(full)
        )));
    }
    let wanted = py_max(request.own_need_in_watt + request.raise_budget_in_watt, minimum);
    Ok(py_min(wanted, full))
}

/// `control_electricity_component_iterative`: send one participant its signal and return the surplus after it, in W.
pub(crate) fn control_electricity_component_iterative(
    request: ParticipantStep,
    inputs: &[f64],
    outputs: &mut Outputs,
) -> f64 {
    let demand = request.current_input.value(inputs);
    let mut available = request.available_surplus_electricity_in_watt;
    if request.component_type.is_offered_the_surplus() {
        outputs.set(request.current_output, available);
        available -= demand;
    } else if request.component_type.is_consumer() {
        if available > 0.0 {
            available -= demand;
            outputs.set(request.current_output, available);
        } else {
            outputs.set(request.current_output, -demand);
            available -= demand;
        }
    } else if request.component_type.is_chp() {
        available += demand;
        outputs.set(request.current_output, available);
    } else if request.component_type.is_surplus_controller_district() {
        if available > 0.0 {
            available -= demand;
            outputs.set(request.current_output, available);
        } else {
            outputs.set(request.current_output, -demand);
        }
    }
    available
}

/// The six lists `sort_source_weights_and_components` returns at timestep 0, with the tags and source names the
/// two pairing methods read from the same ranked inputs.
#[derive(Debug, Clone)]
pub struct SortedWiring {
    /// `inputs_sorted`: the ranked participants' measured inputs.
    pub inputs: Vec<InputPort>,
    /// `component_types_sorted`: each ranked input's first tag as the step's participant kind.
    pub component_types: Vec<Option<ComponentType>>,
    /// Each ranked input's first tag with its enum class prefix, for the dispatch-output lookup.
    pub first_tags: Vec<String>,
    /// `outputs_sorted`: the dispatch outputs found for every weight, deduplicated by port.
    pub outputs: Vec<OutputPort>,
    /// `src_object_name` of every ranked input; None for an input wired to nothing.
    pub input_sources: Vec<Option<String>>,
    /// `production_inputs`, in summation order.
    pub production_inputs: Vec<InputPort>,
    /// `consumption_uncontrolled_inputs`, in summation order.
    pub consumption_uncontrolled_inputs: Vec<InputPort>,
    /// `consumption_ems_controlled_inputs`, in summation order.
    pub consumption_ems_controlled_inputs: Vec<InputPort>,
}

/// What `sort_source_weights_and_components` and the two `pair_*` methods derive from the grown ports at the first
/// step: the ranked participants, their dispatch outputs, three channels and two pairings.
#[derive(Debug, Clone)]
pub struct EmsWiring {
    /// The component's name, which prefixes a port's full name in a wiring refusal.
    pub component_name: String,
    /// The ranked participants' consumption inputs.
    pub inputs: Vec<InputPort>,
    /// The ranked participants' component types, by position.
    pub component_types: Vec<Option<ComponentType>>,
    /// The ranked participants' dispatch outputs, by position; may be longer or shorter than `inputs`.
    pub outputs: Vec<OutputPort>,
    /// The component each ranked input reads from, by position; None where Python has no source name.
    pub input_sources: Vec<Option<String>>,
    /// Each ranked battery's charging limits, by position; None for a participant that is no battery.
    pub battery_limits: Vec<Option<BatteryChargingLimitInputs>>,
    /// The production channel's inputs, in sum order.
    pub production_inputs: Vec<InputPort>,
    /// The uncontrolled consumption channel's inputs, in sum order.
    pub consumption_uncontrolled_inputs: Vec<InputPort>,
    /// The controlled consumption channel's inputs, in sum order.
    pub consumption_ems_controlled_inputs: Vec<InputPort>,
    /// The space-heating heat pump's information inputs; None without such a ranked heat pump.
    pub heat_pump_information: Option<HeatPumpInformationInputs>,
}

impl EmsWiring {
    /// Derive the wiring from a whole hand-over's ports as wired, in the order Python's first step derives it.
    ///
    /// A refusal of the wiring belongs to the step, not to construction: the first of the three methods to refuse is
    /// returned beside the partly derived wiring, as [`EmsTwin`] raises it at timestep 0. Python assigns the six
    /// lists only after `sort_source_weights_and_components` returns, and pairs the batteries before the heat pump.
    ///
    /// # Errors
    /// A `ValueError` refusal for a hand-over whose grown ports are not inputs and outputs of the component.
    pub fn from_handover(handover: &Handover) -> Result<(Self, Option<Refusal>), Refusal> {
        let wired = WiredPorts::from_handover(handover)?;
        let sorted = match sort_source_weights_and_components(&wired) {
            Ok(sorted) => sorted,
            Err(refusal) => return Ok((Self::empty(&handover.component_name), Some(refusal))),
        };
        let mut wiring = Self::from_sorted(&handover.component_name, &sorted);
        let limits = match pair_battery_charging_limit_inputs(&wired, &sorted) {
            Ok(limits) => limits,
            Err(refusal) => return Ok((wiring, Some(refusal))),
        };
        wiring.battery_limits = limits;
        match pair_heat_pump_information_inputs(&wired, &sorted) {
            Ok(information) => {
                wiring.heat_pump_information = information;
                Ok((wiring, None))
            }
            Err(refusal) => Ok((wiring, Some(refusal))),
        }
    }

    /// Python's `__init__`: all six lists start empty and the two pairings are empty.
    fn empty(component_name: &str) -> Self {
        Self {
            component_name: component_name.to_owned(),
            inputs: Vec::new(),
            component_types: Vec::new(),
            outputs: Vec::new(),
            input_sources: Vec::new(),
            battery_limits: Vec::new(),
            production_inputs: Vec::new(),
            consumption_uncontrolled_inputs: Vec::new(),
            consumption_ems_controlled_inputs: Vec::new(),
            heat_pump_information: None,
        }
    }

    /// `i_simulate` at timestep 0: keep the six lists sorting returned, before either pairing runs.
    fn from_sorted(component_name: &str, sorted: &SortedWiring) -> Self {
        Self {
            component_name: component_name.to_owned(),
            inputs: sorted.inputs.clone(),
            component_types: sorted.component_types.clone(),
            outputs: sorted.outputs.clone(),
            input_sources: sorted.input_sources.clone(),
            battery_limits: vec![None; sorted.inputs.len()],
            production_inputs: sorted.production_inputs.clone(),
            consumption_uncontrolled_inputs: sorted.consumption_uncontrolled_inputs.clone(),
            consumption_ems_controlled_inputs: sorted.consumption_ems_controlled_inputs.clone(),
            heat_pump_information: None,
        }
    }

    /// `read_heat_pump_own_need_in_watt`: the heat pump's own need in this pass, in W; 0 without such a heat pump.
    ///
    /// # Errors
    /// A `ValueError` refusal if the own need or the hot-water draw is negative.
    fn read_heat_pump_own_need_in_watt(&self, inputs: &[f64]) -> Result<f64, Refusal> {
        let Some(information) = self.heat_pump_information else {
            return Ok(0.0);
        };
        let mut hot_water_draw_in_watt = 0.0;
        let mut hot_water_charge_is_own_need = false;
        if let (Some(draw), Some(charge)) =
            (information.hot_water_draw_in_watt, information.hot_water_charge_is_own_need)
        {
            hot_water_draw_in_watt = draw.value(inputs);
            hot_water_charge_is_own_need = charge.value(inputs) > HOT_WATER_CHARGE_IS_OWN_NEED_THRESHOLD;
        }
        heat_pump_own_need_in_watt(HeatPumpOwnNeed {
            space_heating_own_need_in_watt: information.own_need_electrical_power_in_watt.value(inputs),
            hot_water_draw_in_watt,
            hot_water_charge_is_own_need,
        })
    }

    /// `distribute_available_surplus_electricity_iterative`: hand the surplus to the ranked participants and
    /// return the grid balance, the surplus after the battery and the raise's budget, in W.
    ///
    /// # Errors
    /// A `ValueError` refusal if there are fewer outputs or component types than inputs; a `KeyError` refusal if a
    /// ranked battery has no paired charging limits; the `ValueError` of a negative charging limit.
    fn distribute(
        &self,
        request: Distribution,
        inputs: &[f64],
        outputs: &mut Outputs,
    ) -> Result<SurplusAfterParticipants, Refusal> {
        if self.outputs.len() < self.inputs.len() || self.component_types.len() < self.inputs.len() {
            return Err(self.too_few_outputs_refusal());
        }
        let mut available = request.available_surplus_electricity_in_watt;
        let mut surplus_after_battery_in_watt = available;
        let mut raise_budget_in_watt = available;
        for index in 0..self.inputs.len() {
            let component_type = self.component_types[index];
            let surplus_before = available;
            available = control_electricity_component_iterative(
                ParticipantStep {
                    available_surplus_electricity_in_watt: available,
                    component_type,
                    current_input: self.inputs[index],
                    current_output: self.outputs[index],
                },
                inputs,
                outputs,
            );
            if component_type.is_battery() {
                let limits = self.battery_limit(index)?;
                let maximum = limits.maximum_charging_power_in_watt.value(inputs);
                let minimum = limits.minimum_charging_power_in_watt.value(inputs);
                surplus_after_battery_in_watt -= battery_charging_share_in_watt(BatteryChargingShare {
                    surplus_in_watt: surplus_after_battery_in_watt,
                    maximum_charging_power_in_watt: maximum,
                    minimum_charging_power_in_watt: minimum,
                })?;
                raise_budget_in_watt -= battery_charging_share_in_watt(BatteryChargingShare {
                    surplus_in_watt: raise_budget_in_watt,
                    maximum_charging_power_in_watt: maximum,
                    minimum_charging_power_in_watt: minimum,
                })?;
            } else {
                let realized_change = available - surplus_before;
                surplus_after_battery_in_watt += realized_change;
                raise_budget_in_watt = raise_budget_after_participant_in_watt(RaiseBudgetAfterParticipant {
                    budget_in_watt: raise_budget_in_watt,
                    component_type,
                    realized_change_in_watt: realized_change,
                    heat_pump_own_need_in_watt: request.heat_pump_own_need_in_watt,
                });
            }
        }
        Ok(SurplusAfterParticipants {
            grid_balance_in_watt: available,
            surplus_after_battery_in_watt,
            raise_budget_in_watt,
        })
    }

    /// One ranked battery's charging limits, paired with it by its source component's name.
    ///
    /// # Errors
    /// A `KeyError` refusal, as Python's dictionary lookup raises, when the pairing is missing.
    fn battery_limit(&self, index: usize) -> Result<BatteryChargingLimitInputs, Refusal> {
        if let Some(Some(limits)) = self.battery_limits.get(index) {
            return Ok(*limits);
        }
        let key = match self.input_sources.get(index) {
            Some(Some(name)) => component::python_string(name),
            Some(None) | None => "None".to_string(),
        };
        Err(Refusal::new("KeyError", key))
    }

    /// The refusal `distribute_available_surplus_electricity_iterative` raises for too few outputs or types.
    fn too_few_outputs_refusal(&self) -> Refusal {
        let inputs: Vec<String> =
            self.inputs.iter().map(|port| ComponentInput::new(&self.component_name, port.name).fullname).collect();
        let outputs: Vec<String> =
            self.outputs.iter().map(|port| ComponentInput::new(&self.component_name, port.name).fullname).collect();
        Refusal::value_error(format!(
            concat!(
                "Lengths of inputs, component types, and outputs must match. Got {}, {}, and {}.",
                "Make sure all inputs have the same source weight as the corresponding output! ",
                "Please check all your default and manual connections. \n",
                "Inputs: {} \n",
                "Outputs: {} \n"
            ),
            self.inputs.len(),
            self.component_types.len(),
            self.outputs.len(),
            component::python_names(inputs.iter().map(String::as_str)),
            component::python_names(outputs.iter().map(String::as_str)),
        ))
    }
}

/// `L2GenericEnergyManagementSystem.sort_source_weights_and_components`: rank the participants and read the three
/// channels, from the grown ports alone.
///
/// An input of the monitored-only weight is no participant. A participant's kind is its first tag; the dispatch
/// outputs are looked up by that tag, `ELECTRICITY_TARGET` and the participant's weight, and deduplicated by port as
/// `OrderedDict.fromkeys` does. The channels are the class's declared tag sets, queried in summation order.
///
/// # Errors
/// An `IndexError` refusal for a grown input with no tags, where Python indexes `source_tags[0]`, and a
/// `ChannelDeclarationError` for a channel the class declares none of.
pub fn sort_source_weights_and_components(wired: &WiredPorts<'_>) -> Result<SortedWiring, Refusal> {
    let ranked: Vec<DynamicInputPort<'_>> =
        wired.inputs.iter().copied().filter(|element| element.entry.weight != MONITORED_ONLY_WEIGHT).collect();
    let first_tags = ranked
        .iter()
        .map(|element| {
            element.entry.tags.first().cloned().ok_or_else(|| Refusal::new("IndexError", "list index out of range"))
        })
        .collect::<Result<Vec<String>, Refusal>>()?;
    let mut sortindex: Vec<usize> = (0..ranked.len()).collect();
    sortindex.sort_by_key(|&index| ranked[index].entry.weight);
    let inputs: Vec<InputPort> = sortindex.iter().map(|&index| ranked[index].port).collect();
    let tags: Vec<String> = sortindex.iter().map(|&index| first_tags[index].clone()).collect();
    let component_types: Vec<Option<ComponentType>> = tags.iter().map(|tag| participant_of_tag(tag)).collect();
    let input_sources: Vec<Option<String>> =
        sortindex.iter().map(|&index| wired.source_name(&ranked[index]).map(str::to_owned)).collect();
    let mut outputs: Vec<OutputPort> = Vec::new();
    for (position, &index) in sortindex.iter().enumerate() {
        let found = get_all_dynamic_outputs(
            wired,
            &[tags[position].as_str(), ELECTRICITY_TARGET_TAG],
            ranked[index].entry.weight,
        );
        for element in found {
            // Python's `if output is not None` cannot fail: the lookup returns ports, never None. Its dedup is by
            // port identity, which a bound output's position in `output_names` gives here.
            if !outputs.contains(&element.port) {
                outputs.push(element.port);
            }
        }
    }
    Ok(SortedWiring {
        inputs,
        component_types,
        first_tags: tags,
        outputs,
        input_sources,
        production_inputs: channel_ports(wired, PRODUCTION_CHANNEL)?,
        consumption_uncontrolled_inputs: channel_ports(wired, CONSUMPTION_UNCONTROLLED_CHANNEL)?,
        consumption_ems_controlled_inputs: channel_ports(wired, CONSUMPTION_CONTROLLED_CHANNEL)?,
    })
}

/// `get_channel_inputs`, reduced to the bound ports the step sums.
///
/// # Errors
/// A `ChannelDeclarationError` refusal if the class declares no channel of that key.
fn channel_ports(wired: &WiredPorts<'_>, key: &str) -> Result<Vec<InputPort>, Refusal> {
    Ok(get_channel_inputs(wired, key)?.iter().map(|element| element.port).collect())
}

/// The inputs of one channel whose source component is the named battery.
fn inputs_from_battery<'a>(
    wired: &WiredPorts<'a>,
    channel: &[DynamicInputPort<'a>],
    battery_name: Option<&str>,
) -> Vec<DynamicInputPort<'a>> {
    channel.iter().copied().filter(|element| wired.source_name(element) == battery_name).collect()
}

/// `L2GenericEnergyManagementSystem.pair_battery_charging_limit_inputs`: each ranked battery's two limits.
///
/// A limit input belongs to a battery when it comes from the same component. Python requires exactly one input on
/// each of its two channels per ranked battery and refuses a missing or doubled one, or a battery without a source
/// name.
///
/// # Errors
/// A `ValueError` refusal naming the battery, the channels that are missing or doubled and their counts.
pub fn pair_battery_charging_limit_inputs(
    wired: &WiredPorts<'_>,
    sorted: &SortedWiring,
) -> Result<Vec<Option<BatteryChargingLimitInputs>>, Refusal> {
    let keys = [STORAGE_MAXIMUM_CHARGING_POWER_CHANNEL, STORAGE_MINIMUM_CHARGING_POWER_CHANNEL];
    let channels = keys
        .iter()
        .map(|key| get_channel_inputs(wired, key))
        .collect::<Result<Vec<Vec<DynamicInputPort<'_>>>, Refusal>>()?;
    let mut limits = vec![None; sorted.inputs.len()];
    for (index, component_type) in sorted.component_types.iter().enumerate() {
        if !component_type.is_battery() {
            continue;
        }
        let battery_name = sorted.input_sources[index].clone();
        let found: Vec<Vec<DynamicInputPort<'_>>> =
            channels.iter().map(|channel| inputs_from_battery(wired, channel, battery_name.as_deref())).collect();
        let missing: Vec<usize> = (0..keys.len()).filter(|channel| found[*channel].len() != 1).collect();
        if !missing.is_empty() || battery_name.is_none() {
            let missing_keys: Vec<&str> = missing.iter().map(|&channel| keys[channel]).collect();
            let counts: Vec<usize> = missing.iter().map(|&channel| found[channel].len()).collect();
            return Err(battery_pairing_refusal(wired.component_name, battery_name.as_deref(), &missing_keys, &counts));
        }
        limits[index] = Some(BatteryChargingLimitInputs {
            maximum_charging_power_in_watt: found[0][0].port,
            minimum_charging_power_in_watt: found[1][0].port,
        });
    }
    Ok(limits)
}

/// The `ValueError` of `pair_battery_charging_limit_inputs`, with Python's list and `None` spellings.
fn battery_pairing_refusal(
    component_name: &str,
    battery_name: Option<&str>,
    missing: &[&str],
    counts: &[usize],
) -> Refusal {
    Refusal::value_error(format!(
        "{component_name}: the battery '{}' needs exactly one input on each of the channels {}, got {}. Wire its \
         MaximumChargingPowerInWatt and MinimumChargingPowerInWatt to the energy manager: the manager computes the \
         battery's share of a surplus from them.",
        battery_name.unwrap_or("None"),
        component::python_names(missing.iter().copied()),
        component::python_ints(counts),
    ))
}

/// The ranked inputs of one component type, in rank order.
fn ranked_of_type(sorted: &SortedWiring, component_type: ComponentType) -> Vec<InputPort> {
    sorted
        .inputs
        .iter()
        .zip(&sorted.component_types)
        .filter(|(_, kind)| **kind == Some(component_type))
        .map(|(port, _)| *port)
        .collect()
}

/// `L2GenericEnergyManagementSystem.pair_heat_pump_information_inputs`: PV mode's information inputs, or None
/// without a ranked space-heating heat pump.
///
/// A ranked space-heating heat pump needs one input on each of its three information channels; a ranked hot-water
/// heat pump beside it needs its controller's own-charge signal and gives the own need its hot-water draw.
///
/// # Errors
/// A `ValueError` refusal for more than one space-heating or hot-water heat pump, for a missing or doubled
/// information channel, or for an own-charge signal without a hot-water heat pump.
pub fn pair_heat_pump_information_inputs(
    wired: &WiredPorts<'_>,
    sorted: &SortedWiring,
) -> Result<Option<HeatPumpInformationInputs>, Refusal> {
    let space_heating = ranked_of_type(sorted, ComponentType::HeatPumpBuilding);
    let hot_water = ranked_of_type(sorted, ComponentType::HeatPumpDhw);
    let own_charge = get_channel_inputs(wired, HOT_WATER_OWN_CHARGE_CHANNEL)?;
    if space_heating.is_empty() {
        return Ok(None);
    }
    let keys = [HEAT_PUMP_FULL_LOAD_CHANNEL, HEAT_PUMP_MINIMUM_LOAD_CHANNEL, HEAT_PUMP_OWN_NEED_CHANNEL];
    let found = keys
        .iter()
        .map(|key| get_channel_inputs(wired, key))
        .collect::<Result<Vec<Vec<DynamicInputPort<'_>>>, Refusal>>()?;
    let missing: Vec<&str> = keys
        .iter()
        .enumerate()
        .filter(|(channel, _)| found[*channel].len() != 1)
        .map(|(channel, _)| keys[channel])
        .collect();
    let expected_own_charge_count = if hot_water.is_empty() { 0 } else { 1 };
    if space_heating.len() > 1
        || hot_water.len() > 1
        || !missing.is_empty()
        || own_charge.len() != expected_own_charge_count
    {
        return Err(heat_pump_information_refusal(
            wired.component_name,
            space_heating.len(),
            hot_water.len(),
            &missing,
            expected_own_charge_count,
            own_charge.len(),
        ));
    }
    Ok(Some(HeatPumpInformationInputs {
        full_load_electrical_power_in_watt: found[0][0].port,
        minimum_load_electrical_power_in_watt: found[1][0].port,
        own_need_electrical_power_in_watt: found[2][0].port,
        hot_water_charge_is_own_need: own_charge.first().map(|element| element.port),
        hot_water_draw_in_watt: hot_water.first().copied(),
    }))
}

/// The `ValueError` of `pair_heat_pump_information_inputs`, with Python's spelling of the channel keys.
fn heat_pump_information_refusal(
    component_name: &str,
    space_heating_count: usize,
    hot_water_count: usize,
    missing: &[&str],
    expected_own_charge_count: usize,
    own_charge_count: usize,
) -> Refusal {
    let keys = [HEAT_PUMP_FULL_LOAD_CHANNEL, HEAT_PUMP_MINIMUM_LOAD_CHANNEL, HEAT_PUMP_OWN_NEED_CHANNEL];
    Refusal::value_error(format!(
        "{component_name}: PV mode needs one ranked space-heating heat pump ({space_heating_count} found), at most \
         one hot-water heat pump ({hot_water_count} found), exactly one input on each of the channels {} (missing or \
         doubled: {}) and {expected_own_charge_count} on '{}' ({own_charge_count} found). Wire the heat pump's \
         ElectricalPowerAtFullLoadSpaceHeatingInWatt and ElectricalPowerAtMinimumLoadSpaceHeatingInWatt, its \
         space-heating controller's OwnNeedElectricalPowerInWatt and, with hot water, its hot-water controller's \
         ChargesWithoutRaise to the energy manager: it decides the raise from them.",
        component::python_names(keys),
        component::python_names(missing.iter().copied()),
        HOT_WATER_OWN_CHARGE_CHANNEL,
    ))
}

/// `my_component_inputs` and `my_component_outputs` as the KPI methods read them, from the ports as wired.
///
/// A dispatch output's participant is found from the tags and weights of the grown ports and from the source each
/// grown input reads; a `ComponentRun` carries only an output's name, unit and column. Python's
/// `dispatch_target_component_type`, `dispatch_measuring_input` and `dispatch_target_kpi_source` read these lists on
/// `self`. The hand-over carries no participant's `ComponentID` or `DisplayConfig`, so a target's KPI source is
/// rebuilt from the runtime name of the component its measuring input reads.
#[derive(Debug, Clone)]
struct KpiWiring {
    /// `my_component_inputs`, in creation order, each with the source its created input reads.
    inputs: Vec<KpiInput>,
    /// `my_component_outputs`, in creation order.
    outputs: Vec<DynamicOutput>,
}

/// One grown input of [`KpiWiring`] and the far end of its wire.
#[derive(Debug, Clone)]
struct KpiInput {
    /// `DynamicConnectionInput`: the input's name, tags and weight.
    entry: DynamicInput,
    /// `ComponentInput.source_output`'s component, field, load type and unit.
    source: InputSource,
}

impl KpiWiring {
    /// Hold the grown ports of a whole hand-over, pairing every grown input with the source its name reads.
    ///
    /// # Errors
    /// A `ValueError` refusal for a hand-over whose grown inputs are not declared inputs, or whose sources are
    /// missing, as a whole dynamic component's hand-over requires.
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let wired = handover.dynamic_ports()?;
        let inputs = wired
            .inputs
            .iter()
            .map(|entry| {
                let index =
                    handover.input_names.iter().position(|name| name == &entry.field_name).ok_or_else(|| {
                        Refusal::value_error(format!(
                            "The hand-over of {} declares no input {} for its ports as wired.",
                            handover.component_name, entry.field_name
                        ))
                    })?;
                let source = wired.sources.get(index).cloned().ok_or_else(|| {
                    Refusal::value_error(format!(
                        "The hand-over of {} names no source for input {}.",
                        handover.component_name, entry.field_name
                    ))
                })?;
                Ok(KpiInput { entry: entry.clone(), source })
            })
            .collect::<Result<Vec<_>, Refusal>>()?;
        Ok(Self { inputs, outputs: wired.outputs.to_vec() })
    }
}

/// `L2GenericEnergyManagementSystem.dispatch_target_component_type`: the participant kind a grown output steers.
///
/// A matching output with no `ELECTRICITY_TARGET` tag is no dispatch output; otherwise the first tag that names a
/// `ComponentType` says which kind of participant it steers.
fn dispatch_target_component_type(wiring: &KpiWiring, field_name: &str) -> Option<ComponentType> {
    for dynamic_output in &wiring.outputs {
        if dynamic_output.field_name != field_name {
            continue;
        }
        if !dynamic_output.has_tag(ELECTRICITY_TARGET_TAG) {
            return None;
        }
        return dynamic_output.tags.iter().find_map(|tag| participant_of_tag(tag.as_str()));
    }
    None
}

/// `kpi_by_dispatch_target`: the name of the grid-share KPI of one dispatch target, or None for a target with none.
pub(crate) fn grid_share_kpi_name(dispatch_target: ComponentType) -> Option<&'static str> {
    match dispatch_target {
        ComponentType::HeatPumpBuilding => Some("Space heating heat pump electricity from grid"),
        ComponentType::HeatPumpDhw => Some("Domestic hot water heat pump electricity from grid"),
        ComponentType::Residents => Some("Residents' electricity consumption from grid"),
        ComponentType::ElectricHeatingSh => Some("Space heating electric heater electricity from grid"),
        ComponentType::ElectricHeatingDhw => Some("Domestic hot water electric heater electricity from grid"),
        ComponentType::SolarThermalSystem => Some("Domestic hot water solar thermal system electricity from grid"),
        ComponentType::CarBattery => Some("Electric car electricity consumption from grid"),
        _ => None,
    }
}

/// `numpy.ndarray.clip(min=0.0)`: keep a NaN, as numpy's clip does, and otherwise Python's `max(0.0, value)`.
fn clip_at_zero(value: f64) -> f64 {
    if value.is_nan() {
        value
    } else {
        py_max(0.0, value)
    }
}

/// `L2GenericEnergyManagementSystem.offered_participant_grid_draw_in_watt`: what a participant offered the surplus
/// takes from the grid in every step, in W. The offer covers the draw only where the offer is positive.
///
/// # Errors
/// A `ValueError` refusal when the offer and the realized draw do not cover the same number of steps.
pub(crate) fn offered_participant_grid_draw_in_watt(
    surplus_offered_in_watt: &[f64],
    realized_draw_in_watt: &[f64],
) -> Result<Vec<f64>, Refusal> {
    if surplus_offered_in_watt.len() != realized_draw_in_watt.len() {
        return Err(Refusal::value_error(format!(
            "The offer ({} steps) and the realized draw ({} steps) must cover the same steps.",
            surplus_offered_in_watt.len(),
            realized_draw_in_watt.len()
        )));
    }
    let offer_in_watt: Vec<f64> = surplus_offered_in_watt.iter().map(|&value| clip_at_zero(value)).collect();
    Ok(realized_draw_in_watt.iter().zip(&offer_in_watt).map(|(&draw, &offer)| clip_at_zero(draw - offer)).collect())
}

/// `L2GenericEnergyManagementSystem.dispatch_measuring_input`: the input that measures a dispatch output's
/// participant, paired by the output's weight and component-type tags.
///
/// # Errors
/// A `ValueError` refusal where Python refuses a missing or doubled dispatch output, a missing or doubled paired
/// input, or a measuring input that reads no component output.
fn dispatch_measuring_input<'a>(
    wiring: &'a KpiWiring,
    field_name: &str,
    component_name: &str,
) -> Result<&'a KpiInput, Refusal> {
    let dispatch_entries: Vec<&DynamicOutput> =
        wiring.outputs.iter().filter(|entry| entry.field_name == field_name).collect();
    if dispatch_entries.len() != 1 {
        return Err(Refusal::value_error(format!(
            "{component_name}: '{field_name}' is not exactly one dispatch output ({count} found), so the participant \
             it steers cannot be named.",
            count = dispatch_entries.len()
        )));
    }
    let dispatch = dispatch_entries[0];
    let component_types: Vec<ComponentType> =
        dispatch.tags.iter().filter_map(|tag| participant_of_tag(tag.as_str())).collect();
    let paired: Vec<&KpiInput> = wiring
        .inputs
        .iter()
        .filter(|input| {
            input.entry.weight == dispatch.weight
                && input
                    .entry
                    .tags
                    .first()
                    .and_then(|tag| participant_of_tag(tag.as_str()))
                    .is_some_and(|kind| component_types.contains(&kind))
        })
        .collect();
    if paired.len() != 1 {
        let types: Vec<&str> = component_types.iter().map(|kind| kind.qualified_name()).collect();
        let names: Vec<&str> = paired.iter().map(|input| input.entry.field_name.as_str()).collect();
        return Err(Refusal::value_error(format!(
            "{component_name}: the dispatch output '{field_name}' (weight {}, {}) pairs with {} inputs ({}); exactly \
             one input measuring the participant must share its weight and component type, or its KPI cannot name \
             the participant it is reported for.",
            dispatch.weight,
            component::python_names(types.iter().copied()),
            paired.len(),
            component::python_names(names.iter().copied()),
        )));
    }
    let measuring_input = paired[0];
    let source = &measuring_input.source;
    if source.source_object_name.is_none()
        || source.source_field_name.is_none()
        || source.load_type.is_none()
        || source.unit.is_none()
    {
        return Err(Refusal::value_error(format!(
            "{component_name}: the input '{}' that pairs with the dispatch output '{field_name}' is not connected to \
             a component's output (source '{}.{}'), so the participant's identity is unknown.",
            measuring_input.entry.field_name,
            source.source_object_name.as_deref().unwrap_or("None"),
            source.source_field_name.as_deref().unwrap_or("None"),
        )));
    }
    Ok(measuring_input)
}

/// `L2GenericEnergyManagementSystem.dispatch_target_kpi_source`: the source of the participant one dispatch output
/// steers. The hand-over identifies the participant by the runtime name of the output its measuring input reads.
///
/// # Errors
/// The `ValueError` of [`dispatch_measuring_input`], or of a KPI source without a runtime name.
fn dispatch_target_kpi_source(
    wiring: &KpiWiring,
    field_name: &str,
    component_name: &str,
) -> Result<KpiSource, Refusal> {
    let measuring_input = dispatch_measuring_input(wiring, field_name, component_name)?;
    let name = measuring_input.source.source_object_name.as_deref().ok_or_else(|| {
        Refusal::value_error(format!(
            "{component_name}: the dispatch output '{field_name}' names no participant to report a KPI for."
        ))
    })?;
    if name.is_empty() {
        return Err(Refusal::value_error("A KPI source needs a non-empty runtime name."));
    }
    Ok(KpiSource::for_component(name, name, Vec::new(), None, None, None))
}

/// The `ValueError` of the car's draw output not being registered at its global index in `all_outputs`.
fn car_draw_refusal(name: &str, field: &str) -> Refusal {
    Refusal::value_error(format!(
        "The car's draw {name} # {field} is not registered at its global index in the outputs, so its result column \
         is unknown."
    ))
}

/// The car's grid-share series: the offer's own column and the draw's column of another component, as
/// `get_component_kpi_entries` reads `postprocessing_results.iloc[:, index]` and `.iloc[:, draw_output.global_index]`.
///
/// # Errors
/// The `ValueError` of [`dispatch_measuring_input`], of a draw output missing from the results, or of
/// [`offered_participant_grid_draw_in_watt`].
fn offered_grid_draw_series(
    wiring: &KpiWiring,
    run: &ComponentRun<'_>,
    output: &OutputColumn,
    offer_column: &[f64],
) -> Result<Vec<f64>, Refusal> {
    let measuring_input = dispatch_measuring_input(wiring, &output.field_name, run.component_name())?;
    let source = &measuring_input.source;
    let (name, field) = match (&source.source_object_name, &source.source_field_name) {
        (Some(name), Some(field)) => (name.as_str(), field.as_str()),
        _ => return Err(car_draw_refusal("None", "None")),
    };
    let outputs = run.results().outputs();
    let global_index = outputs
        .iter()
        .position(|candidate| candidate.component_name == name && candidate.field_name == field)
        .ok_or_else(|| car_draw_refusal(name, field))?;
    let registered = &outputs[global_index];
    if source.load_type.as_deref() != Some(registered.load_type.as_str())
        || source.unit.as_deref() != Some(registered.unit.as_str())
    {
        return Err(car_draw_refusal(name, field));
    }
    offered_participant_grid_draw_in_watt(offer_column, run.results().column(global_index))
}

/// The grid-share series of one dispatch output: a car's draw beyond its offer, or the negative part of a dispatch.
///
/// # Errors
/// The refusals of [`offered_grid_draw_series`].
fn grid_share_series(
    wiring: &KpiWiring,
    run: &ComponentRun<'_>,
    output: &OutputColumn,
    column: &[f64],
    dispatch_target: ComponentType,
) -> Result<Vec<f64>, Refusal> {
    if dispatch_target == ComponentType::CarBattery {
        offered_grid_draw_series(wiring, run, output, column)
    } else {
        Ok(column.iter().copied().filter(|value| *value < 0.0).collect())
    }
}

/// The energy manager's step: what `i_simulate`, `i_save_state` and `i_restore_state` read and write.
#[derive(Debug, Clone)]
pub struct EmsTwin {
    /// The four configuration fields the step reads.
    pub config: EmsConfig,
    /// The ranked participants and channels, derived from the ports as wired.
    pub wiring: EmsWiring,
    /// The grown ports and their sources, as the class's KPI lookups read them.
    kpi_wiring: KpiWiring,
    /// The refusal the first step raises for a wiring the ranking or pairing rejects; None for a good wiring.
    wiring_refusal: Option<Refusal>,
    /// The decision at the end of the step and the one saved at its start; only the saved one is read.
    state: Memento<EmsState>,
    /// The two static inputs.
    inputs: EmsInputs,
    /// The eight static outputs.
    outputs: EmsOutputs,
    /// The run's simulation parameters `__init__` holds; the step reads none of them.
    parameters: SimulationParameters,
}

impl EmsTwin {
    /// The run's simulation parameters a whole component is built with.
    pub fn simulation_parameters(&self) -> &SimulationParameters {
        &self.parameters
    }

    /// `i_prepare_simulation`: Python's method is empty, so a whole component prepares nothing after construction.
    fn i_prepare_simulation(&self) {}
    /// `decide_raise`: the decision of one unforced pass and the heat pump's power target, in W.
    ///
    /// # Errors
    /// A `ValueError` refusal if PV mode is on and the heat pump's minimum load lies outside `[0, full load]`.
    fn decide_raise(
        &self,
        inputs: &[f64],
        surplus: SurplusAfterParticipants,
        own_need_in_watt: f64,
    ) -> Result<RaiseDecision, Refusal> {
        let raised_in_previous_step = self.state.saved.set_temperatures_are_raised;
        let Some(information) = self.wiring.heat_pump_information else {
            return Ok(RaiseDecision {
                set_temperatures_are_raised: raises_set_temperatures(RaiseSetTemperatures {
                    surplus_after_battery_in_watt: surplus.surplus_after_battery_in_watt,
                    raised_in_previous_step,
                }),
                power_target_in_watt: 0.0,
            });
        };
        let minimum_load = information.minimum_load_electrical_power_in_watt.value(inputs);
        let pv_mode = runs_pv_mode(PvMode {
            raise_budget_in_watt: surplus.raise_budget_in_watt,
            own_need_in_watt,
            minimum_load_electrical_power_in_watt: minimum_load,
            pv_mode_in_previous_step: raised_in_previous_step,
        });
        if !pv_mode {
            return Ok(RaiseDecision { set_temperatures_are_raised: false, power_target_in_watt: 0.0 });
        }
        let power_target_in_watt = pv_mode_power_target_in_watt(PowerTarget {
            own_need_in_watt,
            raise_budget_in_watt: surplus.raise_budget_in_watt,
            minimum_load_electrical_power_in_watt: minimum_load,
            full_load_electrical_power_in_watt: information.full_load_electrical_power_in_watt.value(inputs),
        })?;
        Ok(RaiseDecision { set_temperatures_are_raised: true, power_target_in_watt })
    }

    /// `modify_set_temperatures_for_components_in_case_of_surplus_electricity`: publish the three modifiers.
    fn modify_set_temperatures(&self, set_temperatures_are_raised: bool, outputs: &mut Outputs) {
        for component_type in self.wiring.component_types.iter().take(self.wiring.inputs.len()) {
            if component_type.raises_building_temperatures() {
                let building = if set_temperatures_are_raised {
                    self.config.building_indoor_temperature_offset_in_kelvin
                } else {
                    0.0
                };
                let storage = if set_temperatures_are_raised {
                    self.config.space_heating_water_storage_temperature_offset_value
                } else {
                    0.0
                };
                outputs.set(self.outputs.building_indoor_temperature_modifier, building);
                outputs.set(self.outputs.space_heating_water_storage_temperature_modifier, storage);
            } else if component_type.raises_hot_water_temperature() {
                let modifier = if set_temperatures_are_raised {
                    self.config.domestic_hot_water_storage_temperature_offset_value
                } else {
                    0.0
                };
                outputs.set(self.outputs.domestic_hot_water_storage_temperature_modifier, modifier);
            }
        }
    }
}

/// `L2GenericEnergyManagementSystem`'s post-processing: the grid share of every dispatch output, one priority per
/// ranked participant, maintenance from its CAPEX and the CAPEX the shared helper costs from the device table.
///
/// The class does not declare `MODELS_NO_DEVICE`, so the trait's `false` stays: it reports an entry for every output
/// it has and refuses where Python refuses, rather than answering with a component's zero-cost default.
impl ComponentKpis for EmsTwin {
    /// `get_component_kpi_entries`: one grid-share KPI per dispatch output of a known participant, in `all_outputs`
    /// order, followed by one priority per ranked input.
    ///
    /// # Errors
    /// A `ValueError` refusal where Python's dispatch lookups, the car's draw-output check or the offered-draw clip
    /// refuses.
    fn get_component_kpi_entries(&self, run: &ComponentRun<'_>) -> Result<Vec<KpiEntry>, Refusal> {
        let mut entries = Vec::new();
        for (output, column) in run.own_outputs() {
            if output.unit.as_str() != Units::Watt.name() {
                continue;
            }
            let Some(dispatch_target) = dispatch_target_component_type(&self.kpi_wiring, &output.field_name) else {
                continue;
            };
            let Some(kpi_name) = grid_share_kpi_name(dispatch_target) else {
                continue;
            };
            let series = grid_share_series(&self.kpi_wiring, run, output, column, dispatch_target)?;
            let energy_in_kilowatt_hour = KpiHelperClass::compute_total_energy_from_power_timeseries(
                &series,
                run.simulation_parameters().seconds_per_timestep as f64,
            )
            .abs();
            let mut entry = KpiEntry::new(
                kpi_name,
                Units::Kwh.value(),
                Some(KpiValue::Number(energy_in_kilowatt_hour)),
                KpiTagEnumClass::EnergyManagementSystem,
                run.component_name(),
            );
            entry.source =
                Some(dispatch_target_kpi_source(&self.kpi_wiring, &output.field_name, run.component_name())?);
            entries.push(entry);
        }
        for (index, input_sorted) in self.wiring.inputs.iter().enumerate() {
            entries.push(KpiEntry::new(
                &format!("Priority for {}", input_sorted.name),
                Units::Any.value(),
                Some(KpiValue::Integer(index as i64)),
                KpiTagEnumClass::EnergyManagementSystem,
                run.component_name(),
            ));
        }
        Ok(entries)
    }

    /// `get_cost_opex`: no energy cost, footprint or consumption of its own; maintenance from its CAPEX.
    ///
    /// # Errors
    /// The refusal of [`ComponentKpis::calc_maintenance_cost`] and thereby of the CAPEX helper.
    fn get_cost_opex(&self, run: &ComponentRun<'_>) -> Result<OpexCostDataClass, Refusal> {
        Ok(OpexCostDataClass {
            opex_energy_cost_in_euro: 0.0,
            opex_maintenance_cost_in_euro: Self::calc_maintenance_cost(run)?,
            co2_footprint_in_kg: 0.0,
            total_consumption_in_kwh: 0.0,
            loadtype: LoadTypes::Electricity,
            consumption_for_space_heating_in_kwh: 0.0,
            consumption_for_domestic_hot_water_in_kwh: 0.0,
            kpi_tag: Some(KpiTagEnumClass::EnergyManagementSystem),
        })
    }

    /// `get_cost_capex`: cost one energy management system through the shared helper, then write its rounded figures
    /// back into the configuration, as `overwrite_config_values_with_new_capex_values` does.
    ///
    /// # Errors
    /// The `ValueError` or `KeyError` refusal of the shared CAPEX helper.
    fn get_cost_capex(config: &mut Fields, parameters: &SimulationParameters) -> Result<CapexCostDataClass, Refusal> {
        let capex_cost_data_class = CapexComputationHelperFunctions::compute_capex_costs_and_emissions(
            parameters,
            ComponentType::EnergyManagementSystem,
            Units::Any,
            SIZE_OF_ENERGY_SYSTEM,
            config,
            Some(KpiTagEnumClass::EnergyManagementSystem),
        )?;
        CapexComputationHelperFunctions::overwrite_config_values_with_new_capex_values(config, &capex_cost_data_class);
        Ok(capex_cost_data_class)
    }
}

impl Component for EmsTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let parameters = handover.parameters()?.clone();
        let config = EmsConfig::from_fields(&handover.config)?;
        let (wiring, wiring_refusal) = EmsWiring::from_handover(handover)?;
        let kpi_wiring = KpiWiring::from_handover(handover)?;
        let twin = Self {
            config,
            wiring,
            kpi_wiring,
            wiring_refusal,
            state: Memento::from_initial_state(EmsState { set_temperatures_are_raised: false }),
            inputs: EmsInputs::bind(handover)?,
            outputs: EmsOutputs::bind(handover)?,
            parameters,
        };
        twin.i_prepare_simulation();
        Ok(twin)
    }

    fn simulate(&mut self, step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        if step.timestep == 0 {
            if let Some(refusal) = &self.wiring_refusal {
                return Err(refusal.clone());
            }
        }
        let district = self.inputs.electricity_to_building_from_district.value(inputs);
        outputs.set(self.outputs.electricity_to_building_from_district_output, district);

        let production_in_watt = py_sum(&self.wiring.production_inputs, inputs) + district;
        let consumption_uncontrolled_in_watt = py_sum(&self.wiring.consumption_uncontrolled_inputs, inputs);
        let consumption_ems_controlled_in_watt = py_sum(&self.wiring.consumption_ems_controlled_inputs, inputs);
        let mut available = production_in_watt - consumption_uncontrolled_in_watt;

        if self.config.strategy == OPTIMIZE_OWN_CONSUMPTION_STRATEGY {
            let own_need_in_watt = self.wiring.read_heat_pump_own_need_in_watt(inputs)?;
            let surplus = self.wiring.distribute(
                Distribution {
                    available_surplus_electricity_in_watt: available,
                    heat_pump_own_need_in_watt: own_need_in_watt,
                },
                inputs,
                outputs,
            )?;
            available = surplus.grid_balance_in_watt;
            if !step.force_convergence {
                let decision = self.decide_raise(inputs, surplus, own_need_in_watt)?;
                self.state.current.set_temperatures_are_raised = decision.set_temperatures_are_raised;
                self.modify_set_temperatures(decision.set_temperatures_are_raised, outputs);
                outputs.set(self.outputs.heat_pump_electrical_power_target, decision.power_target_in_watt);
            }
        }

        outputs.set(self.outputs.total_electricity_to_or_from_grid, available);
        outputs.set(
            self.outputs.total_electricity_consumption,
            consumption_uncontrolled_in_watt + consumption_ems_controlled_in_watt,
        );
        Ok(())
    }

    fn save_state(&mut self) {
        self.state.save();
    }

    fn restore_state(&mut self) {
        // `i_restore_state` restores nothing: a pass reads `previous_state`, which no pass changes.
    }

    fn get_state(&self) -> Vec<(String, StateValue)> {
        let mut entries = Vec::new();
        self.state.push_entries(&mut entries);
        entries
    }

    fn set_state(&mut self, path: &str, value: &StateValue) -> Result<(), Refusal> {
        self.state.set(path, value)?;
        Ok(())
    }

    /// `L2GenericEnergyManagementSystem.__init__` declares its ports, feeds and channels from the realized
    /// configuration and the run's parameters alone; [`crate::declaration`] states them.
    ///
    /// # Errors
    /// The refusals of reading a configuration Python's `__init__` refuses.
    fn declare(config: &Fields, parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
        crate::declaration::declare(config, parameters)
    }
}
