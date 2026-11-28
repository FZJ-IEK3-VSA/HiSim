//! HiSim's `L2GenericEnergyManagementSystem` step in plain Rust, mirroring
//! `hisim/components/controller_l2_energy_management_system.py`: `i_simulate`, `i_save_state`,
//! `i_restore_state` and the pure functions they call.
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

use std::collections::HashMap;

use hisim_twin::numbers::{py_float_repr, py_max, py_min};
use hisim_twin::{Fields, Handover, InputPort, Memento, OutputPort, Outputs, Refusal, StateValue, Step, Twin};
use serde_json::Value;

use crate::component;
use crate::loadtypes::ComponentType;
use crate::ports::{self, EmsInputs, EmsOutputs};

/// The half-width of the band around zero surplus within which the manager keeps the previous step's decision, in W.
pub const SURPLUS_HYSTERESIS_BAND_IN_WATT: f64 = 0.01;
/// The margin of PV mode's two thresholds around the budget the heat pump's minimum load needs, in W.
pub const PV_MODE_MARGIN_IN_WATT: f64 = 100.0;
/// The only strategy whose step distributes the surplus and decides the raise.
pub const OPTIMIZE_OWN_CONSUMPTION_STRATEGY: &str = "optimize_own_consumption";
/// The flag above which a hot-water charge is the hot-water controller's own need, in
/// `read_heat_pump_own_need_in_watt`.
pub const HOT_WATER_CHARGE_IS_OWN_NEED_THRESHOLD: f64 = 0.5;

hisim_twin::state_record! {
    /// `EMSState`: the one decision the manager carries from step to step.
    pub struct EmsState {
        /// Whether the set temperatures are raised at the end of the step.
        set_temperatures_are_raised: bool,
    }
}

/// The four fields of Python's `EMSConfig` the step reads, as `__init__` copies them onto the component.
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
    /// The configuration from the attributes, which hold what the step computes with after `__init__`.
    ///
    /// # Errors
    /// A `ValueError` refusal if the hand-over lacks one of the four fields or holds it in another type.
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let attributes = &handover.attributes;
        Ok(Self {
            strategy: attributes.str("strategy")?.to_owned(),
            building_indoor_temperature_offset_in_kelvin: attributes
                .f64("building_indoor_temperature_offset_in_kelvin")?,
            domestic_hot_water_storage_temperature_offset_value: attributes
                .f64("domestic_hot_water_storage_temperature_offset_value")?,
            space_heating_water_storage_temperature_offset_value: attributes
                .f64("space_heating_water_storage_temperature_offset_value")?,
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
    pub component_type: ComponentType,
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
    pub component_type: ComponentType,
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

/// What `sort_source_weights_and_components` and the two `pair_*` methods derive at the first step, carried by the
/// hand-over's `ems_extra` as port names: the ranked participants and their three channels.
#[derive(Debug, Clone)]
pub struct EmsWiring {
    /// The component's name, which prefixes a port's full name in a wiring refusal.
    component_name: String,
    /// The ranked participants' consumption inputs.
    inputs: Vec<InputPort>,
    /// The ranked participants' component types, by position.
    component_types: Vec<ComponentType>,
    /// The ranked participants' dispatch outputs, by position; may be longer than `inputs`.
    outputs: Vec<OutputPort>,
    /// The component each ranked input reads from, by position; None where Python has no source name.
    input_sources: Vec<Option<String>>,
    /// Each ranked battery's charging limits, by position; None for a participant that is no battery.
    battery_limits: Vec<Option<BatteryChargingLimitInputs>>,
    /// The production channel's inputs, in sum order.
    production_inputs: Vec<InputPort>,
    /// The uncontrolled consumption channel's inputs, in sum order.
    consumption_uncontrolled_inputs: Vec<InputPort>,
    /// The controlled consumption channel's inputs, in sum order.
    consumption_ems_controlled_inputs: Vec<InputPort>,
    /// The space-heating heat pump's information inputs; None without such a ranked heat pump.
    heat_pump_information: Option<HeatPumpInformationInputs>,
}

impl EmsWiring {
    /// Resolve every named port of the hand-over once, at construction.
    ///
    /// # Errors
    /// A `ValueError` refusal if a list or a name is missing, or if a name is not a port of the hand-over.
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let extra = &handover.extra;
        let input_names = string_list(extra, "ranked_input_names")?;
        let type_names = string_list(extra, "ranked_component_types")?;
        let output_names = string_list(extra, "ranked_output_names")?;
        let input_sources = optional_string_list(extra, "ranked_input_sources")?;
        let component_types: Vec<ComponentType> =
            type_names.iter().map(|name| ComponentType::from_name(name)).collect();
        let limits_by_battery = battery_limits_by_name(handover, extra)?;
        let battery_limits = input_sources
            .iter()
            .map(|source| source.as_deref().and_then(|name| limits_by_battery.get(name).copied()))
            .collect();
        Ok(Self {
            component_name: handover.component_name.clone(),
            inputs: bind_inputs(handover, &input_names)?,
            component_types,
            outputs: bind_outputs(handover, &output_names)?,
            input_sources,
            battery_limits,
            production_inputs: bind_inputs(handover, &string_list(extra, "production_input_names")?)?,
            consumption_uncontrolled_inputs: bind_inputs(
                handover,
                &string_list(extra, "consumption_uncontrolled_input_names")?,
            )?,
            consumption_ems_controlled_inputs: bind_inputs(
                handover,
                &string_list(extra, "consumption_ems_controlled_input_names")?,
            )?,
            heat_pump_information: heat_pump_information_from_handover(handover, extra)?,
        })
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
            self.inputs.iter().map(|port| component::full_name(&self.component_name, port.name)).collect();
        let outputs: Vec<String> =
            self.outputs.iter().map(|port| component::full_name(&self.component_name, port.name)).collect();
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

/// The energy manager's step: what `i_simulate`, `i_save_state` and `i_restore_state` read and write.
#[derive(Debug, Clone)]
pub struct EmsTwin {
    /// The four configuration fields the step reads.
    config: EmsConfig,
    /// The ranked participants and channels, resolved from the hand-over by name.
    wiring: EmsWiring,
    /// The refusal the first step raises for a wiring the ranking or pairing rejects; None for a good wiring.
    wiring_refusal: Option<Refusal>,
    /// The decision at the end of the step and the one saved at its start; only the saved one is read.
    state: Memento<EmsState>,
    /// The two static inputs.
    inputs: EmsInputs,
    /// The eight static outputs.
    outputs: EmsOutputs,
}

impl EmsTwin {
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

impl Twin for EmsTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        Ok(Self {
            config: EmsConfig::from_handover(handover)?,
            wiring: EmsWiring::from_handover(handover)?,
            wiring_refusal: wiring_refusal_from_handover(handover)?,
            state: Memento::from_attributes(handover)?,
            inputs: EmsInputs::bind(handover)?,
            outputs: EmsOutputs::bind(handover)?,
        })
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
}

/// The refusal of `sort_source_weights_and_components` or a `pair_*` method at timestep 0, by Python class and
/// message.
///
/// # Errors
/// A `ValueError` refusal if the hand-over's value is neither a string nor null, or names no exception class.
fn wiring_refusal_from_handover(handover: &Handover) -> Result<Option<Refusal>, Refusal> {
    let Some(text) = optional_string(&handover.extra, "wiring_refusal")? else {
        return Ok(None);
    };
    let (class_name, message) = text.split_once(": ").ok_or_else(|| {
        Refusal::value_error(format!("The hand-over's wiring_refusal names no Python exception class: {text}."))
    })?;
    Ok(Some(Refusal::new(class_name, message)))
}

/// A list of port names from the hand-over's extra.
///
/// # Errors
/// A `ValueError` refusal if the key is missing, is not a list, or holds anything but strings.
fn string_list(extra: &Fields, key: &str) -> Result<Vec<String>, Refusal> {
    let value = extra.value(key)?;
    let list = value.as_array().ok_or_else(|| wrong_type(key, "a list of names", value))?;
    list.iter()
        .map(|item| item.as_str().map(str::to_owned).ok_or_else(|| wrong_type(key, "a list of names", item)))
        .collect()
}

/// A list of optional source names: Python's `src_object_name` may be None.
///
/// # Errors
/// A `ValueError` refusal if the key is missing, is not a list, or holds anything but strings and nulls.
fn optional_string_list(extra: &Fields, key: &str) -> Result<Vec<Option<String>>, Refusal> {
    let value = extra.value(key)?;
    let list = value.as_array().ok_or_else(|| wrong_type(key, "a list of names or nulls", value))?;
    list.iter()
        .map(|item| match item {
            Value::Null => Ok(None),
            item => item
                .as_str()
                .map(|name| Some(name.to_owned()))
                .ok_or_else(|| wrong_type(key, "a list of names or nulls", item)),
        })
        .collect()
}

/// A string the hand-over may leave null, such as a refusal or an optional heat-pump input name.
///
/// # Errors
/// A `ValueError` refusal if the key is missing or holds neither a string nor null.
fn optional_string(fields: &Fields, key: &str) -> Result<Option<String>, Refusal> {
    match fields.value(key)? {
        Value::Null => Ok(None),
        value => {
            value.as_str().map(|name| Some(name.to_owned())).ok_or_else(|| wrong_type(key, "a name or null", value))
        }
    }
}

/// An object the hand-over may leave null, such as `heat_pump_information`.
///
/// # Errors
/// A `ValueError` refusal if the key is missing or holds neither an object nor null.
fn optional_fields(fields: &Fields, key: &str) -> Result<Option<Fields>, Refusal> {
    if fields.value(key)?.is_null() {
        Ok(None)
    } else {
        Ok(Some(fields.fields(key)?))
    }
}

/// A port the hand-over may leave null, such as the hot-water charge's own-need flag.
///
/// # Errors
/// A `ValueError` refusal if the key is missing, has the wrong type, or names no input of the hand-over.
fn optional_input(handover: &Handover, fields: &Fields, key: &str) -> Result<Option<InputPort>, Refusal> {
    match optional_string(fields, key)? {
        Some(name) => Ok(Some(ports::input_by_name(handover, &name)?)),
        None => Ok(None),
    }
}

/// Every ranked battery's charging-limit inputs, by the battery's component name.
///
/// # Errors
/// A `ValueError` refusal if the map or one of its names is missing, or a name is not an input of the hand-over.
fn battery_limits_by_name(
    handover: &Handover,
    extra: &Fields,
) -> Result<HashMap<String, BatteryChargingLimitInputs>, Refusal> {
    let by_name = extra.fields("battery_charging_limit_input_names")?;
    let mut limits = HashMap::new();
    for (battery, _) in by_name.entries() {
        let pair = by_name.fields(battery)?;
        limits.insert(
            battery.clone(),
            BatteryChargingLimitInputs {
                maximum_charging_power_in_watt: ports::input_by_name(handover, pair.str("maximum")?)?,
                minimum_charging_power_in_watt: ports::input_by_name(handover, pair.str("minimum")?)?,
            },
        );
    }
    Ok(limits)
}

/// The space-heating heat pump's information inputs, or None without such a ranked heat pump.
///
/// # Errors
/// A `ValueError` refusal if a name is missing or is not an input of the hand-over.
fn heat_pump_information_from_handover(
    handover: &Handover,
    extra: &Fields,
) -> Result<Option<HeatPumpInformationInputs>, Refusal> {
    let Some(information) = optional_fields(extra, "heat_pump_information")? else {
        return Ok(None);
    };
    Ok(Some(HeatPumpInformationInputs {
        full_load_electrical_power_in_watt: ports::input_by_name(handover, information.str("full_load")?)?,
        minimum_load_electrical_power_in_watt: ports::input_by_name(handover, information.str("minimum_load")?)?,
        own_need_electrical_power_in_watt: ports::input_by_name(handover, information.str("own_need")?)?,
        hot_water_charge_is_own_need: optional_input(handover, &information, "hot_water_charge_is_own_need")?,
        hot_water_draw_in_watt: optional_input(handover, &information, "hot_water_draw")?,
    }))
}

/// Bind a list of named inputs to their positions, once.
///
/// # Errors
/// A `ValueError` refusal for the first name the hand-over does not declare as an input.
fn bind_inputs(handover: &Handover, names: &[String]) -> Result<Vec<InputPort>, Refusal> {
    names.iter().map(|name| ports::input_by_name(handover, name)).collect()
}

/// Bind a list of named outputs to their positions, once.
///
/// # Errors
/// A `ValueError` refusal for the first name the hand-over does not declare as an output.
fn bind_outputs(handover: &Handover, names: &[String]) -> Result<Vec<OutputPort>, Refusal> {
    names.iter().map(|name| ports::output_by_name(handover, name)).collect()
}

/// The refusal for a hand-over value of the wrong JSON type.
fn wrong_type(key: &str, expected: &str, value: &Value) -> Refusal {
    Refusal::value_error(format!("The hand-over's {key} should be {expected}, got {value}."))
}
