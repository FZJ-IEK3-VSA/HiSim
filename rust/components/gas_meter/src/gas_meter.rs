//! `hisim/components/gas_meter.py`: `GasMeterConfig`, `GasMeter.__init__`, `sort_inputs_by_channel`,
//! `i_simulate`, `GasMeterState`, `i_save_state` and `i_restore_state`, built from the component's interface alone.
//!
//! The configuration is realized: Python's reader has decoded it, resolved its sized `gas_loadtype` and validated
//! the identity before the hand-over is written, so this module reads each field as the dataclass declares it and
//! ports only the check of `__init__` itself — that the gas is natural gas or green hydrogen. `i_prepare_simulation`
//! prepares nothing. The first step sorts the grown inputs into four channels and refuses a feed whose own unit is
//! not its channel's; that refusal is raised by `simulate`, where Python raises it, with Python's class and message.
//!
//! Every step sums a channel with Python 3.11's built-in `sum` (the integer `0` plus each value, left to right),
//! converts the two mass-flow sums with the factor `__init__` derived, and publishes the balance, the gas from and
//! to the grid and the two cumulative totals. Python is the master: the expressions keep its operations in its order.

use std::collections::BTreeSet;

use hisim_component::{
    Component, DynamicPorts, Fields, Handover, Memento, Outputs, Refusal, StateValue, Step, WireEnum,
};
use serde_json::Value;

use crate::dynamic_component::{
    self, WiredInput, CONSUMPTION_MASS_FLOW_CHANNEL, CONSUMPTION_UNCONTROLLED_CHANNEL, PRODUCTION_CHANNEL,
    PRODUCTION_MASS_FLOW_CHANNEL,
};
use crate::energy_port::watt_hours_per_step_of_one_kilogram_per_second;
use crate::loadtypes::{LoadTypes, Units, MASS_FLOW_MEMBER_NAME};
use crate::ports::{GasMeterOutputs, NamedInput};

/// `ComponentID`: the three serialized fields of the meter's identity, without the reader's identity checks.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ComponentId {
    /// The component's own name, the last part of its runtime key.
    pub name: String,
    /// The building object it belongs to, `None` for a single-building run.
    pub building: Option<String>,
    /// The sub-unit of that building, `None` when the run has none.
    pub unit: Option<String>,
}

/// `GasMeterConfig`: the realized configuration, read as the types its Python dataclass declares.
///
/// The reader has decoded, resolved and validated every field before the hand-over is written, so the optional
/// lifecycle costs are read as optional floats, the identity's name and optional labels as strings, and
/// `gas_loadtype` through [`Fields::wire_enum`]. Neither the identity's names nor the simulation window is
/// checked here; only `GasMeter.__init__`'s gas check belongs to this component.
#[derive(Debug, Clone, PartialEq)]
pub struct GasMeterConfig {
    /// `component_id`: the structured identity of this component.
    pub component_id: ComponentId,
    /// CO2 footprint of the device in kg, or None to look it up in the cost database.
    pub device_co2_footprint_in_kg: Option<f64>,
    /// Investment costs in Euro, or None to look them up.
    pub investment_costs_in_euro: Option<f64>,
    /// Lifetime in years, or None to look it up.
    pub lifetime_in_years: Option<f64>,
    /// Maintenance costs in Euro per year, or None to look them up.
    pub maintenance_costs_in_euro_per_year: Option<f64>,
    /// Subsidy as a percentage of investment costs, or None.
    pub subsidy_as_percentage_of_investment_costs: Option<f64>,
    /// `gas_loadtype`: the gas this meter measures, natural gas or green hydrogen.
    pub gas_loadtype: LoadTypes,
}

impl GasMeterConfig {
    /// Read every realized configuration field with `hisim_component::Fields`, in the dataclass's order.
    ///
    /// `Fields` has no reader for an optional string, so [`optional_str`] reads the identity's nullable labels
    /// through `Fields::value`; no generic decoding or validation of the identity is repeated here.
    ///
    /// # Errors
    /// A `ValueError` refusal if a field is missing or does not have the type Python declares for it.
    pub fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        let component_id = fields.fields("component_id")?;
        Ok(Self {
            component_id: ComponentId {
                name: component_id.str("name")?.to_string(),
                building: optional_str(&component_id, "building")?,
                unit: optional_str(&component_id, "unit")?,
            },
            device_co2_footprint_in_kg: fields.optional_f64("device_co2_footprint_in_kg")?,
            investment_costs_in_euro: fields.optional_f64("investment_costs_in_euro")?,
            lifetime_in_years: fields.optional_f64("lifetime_in_years")?,
            maintenance_costs_in_euro_per_year: fields.optional_f64("maintenance_costs_in_euro_per_year")?,
            subsidy_as_percentage_of_investment_costs: fields
                .optional_f64("subsidy_as_percentage_of_investment_costs")?,
            gas_loadtype: fields.wire_enum::<LoadTypes>("gas_loadtype")?,
        })
    }

    /// `GasMeter.__init__`'s check that the configuration's gas is one the meter can account.
    ///
    /// # Errors
    /// A `ValueError` refusal, with Python's message, for every other `lt.LoadTypes` member.
    pub fn check_gas_loadtype(&self, component_name: &str) -> Result<(), Refusal> {
        if matches!(self.gas_loadtype, LoadTypes::Gas | LoadTypes::GreenHydrogen) {
            return Ok(());
        }
        Err(Refusal::value_error(format!(
            "GasMeter {component_name} has invalid gas loadtype: {}. Either use LoadTypes.GAS or \
             LoadTypes.GREEN_HYDROGEN or add new gas_type",
            self.gas_loadtype.python_str()
        )))
    }
}

/// Read a nullable string of a realized configuration; `null` is Python's `None`.
///
/// `hisim_component::Fields` has no `optional_str`, so this crate holds the one reader it needs. It still goes through
/// `Fields::value`, whose refusal names the missing key.
///
/// # Errors
/// A `ValueError` refusal if the key is missing or holds neither a string nor `null`.
fn optional_str(fields: &Fields, key: &str) -> Result<Option<String>, Refusal> {
    match fields.value(key)? {
        Value::Null => Ok(None),
        value => value
            .as_str()
            .map(|text| Some(text.to_string()))
            .ok_or_else(|| Refusal::value_error(format!("The configuration's {key} should be a string or null."))),
    }
}

hisim_component::state_record! {
    /// `GasMeterState`: the two totals the meter carries from step to step, in Wh, as Python declares them.
    pub struct GasMeterState {
        /// Production since the run began, in Wh.
        cumulative_production_in_watt_hour: f64,
        /// Consumption since the run began, in Wh.
        cumulative_consumption_in_watt_hour: f64,
    }
}

/// `sort_inputs_by_channel`'s four channels, each in Python `sum`'s order.
#[derive(Debug, Clone)]
pub struct MeterWiring {
    /// Gas a participant makes as an energy per step, in Wh.
    pub production: Vec<NamedInput>,
    /// Gas a participant burns as an energy per step, in Wh.
    pub consumption_uncontrolled: Vec<NamedInput>,
    /// Gas a participant burns as a mass flow, in kg/s.
    pub consumption_mass_flow: Vec<NamedInput>,
    /// Gas a participant makes as a mass flow, in kg/s.
    pub production_mass_flow: Vec<NamedInput>,
}

impl MeterWiring {
    /// `i_simulate`'s first pass: derive the four channels from the grown ports and check their units.
    ///
    /// Python derives the wiring at its first step, so a refusal is held and raised by `simulate` rather than by
    /// the constructor. A wiring that the hand-over cannot describe is refused at construction instead.
    ///
    /// # Errors
    /// A `ValueError` refusal for the first feed whose own unit is not its channel's; a `KeyError` for a port
    /// whose unit names no `lt.Units` member; a `ChannelDeclarationError` for an undeclared channel key.
    pub fn from_interface(handover: &Handover, ports: DynamicPorts<'_>) -> Result<Self, Refusal> {
        let wired = dynamic_component::wired_inputs(handover, ports)?;
        sort_inputs_by_channel(&wired, &handover.component_name)
    }
}

/// `GasMeter.sort_inputs_by_channel`: the four channels, in the order Python derives and checks them.
///
/// A mass-flow feed carries the plain consumption or production tag as well, so a plain channel's query returns it
/// too; Python takes it out by `id(component_input)`, which this mirror does by the input's position in
/// `input_names`, one position per created `ComponentInput`.
///
/// # Errors
/// A `ValueError` refusal, with Python's message, for the first feed whose own unit is not its channel's; a
/// `ChannelDeclarationError` for an undeclared channel key.
pub fn sort_inputs_by_channel(inputs: &[WiredInput<'_>], component_name: &str) -> Result<MeterWiring, Refusal> {
    let consumption_mass_flow = dynamic_component::get_channel_inputs(inputs, CONSUMPTION_MASS_FLOW_CHANNEL)?;
    let production_mass_flow = dynamic_component::get_channel_inputs(inputs, PRODUCTION_MASS_FLOW_CHANNEL)?;
    let mass_flows: BTreeSet<usize> =
        consumption_mass_flow.iter().chain(production_mass_flow.iter()).map(|element| element.position).collect();
    let production =
        without_mass_flows(dynamic_component::get_channel_inputs(inputs, PRODUCTION_CHANNEL)?, &mass_flows);
    let consumption_uncontrolled = without_mass_flows(
        dynamic_component::get_channel_inputs(inputs, CONSUMPTION_UNCONTROLLED_CHANNEL)?,
        &mass_flows,
    );
    for (key, channel_inputs) in [
        (PRODUCTION_CHANNEL, &production),
        (CONSUMPTION_UNCONTROLLED_CHANNEL, &consumption_uncontrolled),
        (CONSUMPTION_MASS_FLOW_CHANNEL, &consumption_mass_flow),
        (PRODUCTION_MASS_FLOW_CHANNEL, &production_mass_flow),
    ] {
        let channel = dynamic_component::get_channel(key)?;
        for element in channel_inputs {
            if element.unit != channel.unit {
                return Err(unit_mismatch_refusal(component_name, element, key, channel.unit));
            }
        }
    }
    Ok(MeterWiring {
        production: positions(&production),
        consumption_uncontrolled: positions(&consumption_uncontrolled),
        consumption_mass_flow: positions(&consumption_mass_flow),
        production_mass_flow: positions(&production_mass_flow),
    })
}

/// `sort_inputs_by_channel`'s `if id(component_input) not in mass_flows` for one channel's inputs.
fn without_mass_flows<'a>(inputs: Vec<WiredInput<'a>>, mass_flows: &BTreeSet<usize>) -> Vec<WiredInput<'a>> {
    inputs.into_iter().filter(|element| !mass_flows.contains(&element.position)).collect()
}

/// One channel's inputs as the step's positional readings.
fn positions(inputs: &[WiredInput<'_>]) -> Vec<NamedInput> {
    inputs.iter().map(|element| NamedInput::at(element.position)).collect()
}

/// `sort_inputs_by_channel`'s refusal of a feed whose own unit is not its channel's.
fn unit_mismatch_refusal(
    component_name: &str,
    element: &WiredInput<'_>,
    channel_key: &str,
    channel_unit: Units,
) -> Refusal {
    Refusal::value_error(format!(
        "The gas meter '{component_name}' reads {}.{} in {} on its channel '{}', which is in {}. Feed a mass flow in \
         kg/s with the consumption or the production tag and {MASS_FLOW_MEMBER_NAME}, and an energy per step in Wh \
         with the consumption or the production tag alone.",
        element.source_object_name(),
        element.source_field_name(),
        element.unit.python_value(),
        channel_key,
        channel_unit.python_value()
    ))
}

/// Python 3.11's built-in `sum` over a list of floats: the int `0` plus each value, left to right.
///
/// Python 3.12 compensates a float `sum`; 3.11 does not. An empty channel sums to `0.0`, and a lone `-0.0`
/// becomes `+0.0` on the first addition.
pub fn python_sum(inputs: &[NamedInput], values: &[f64]) -> f64 {
    let mut total = 0.0f64;
    for input in inputs {
        total += input.value(values);
    }
    total
}

/// `GasMeterTwin`: one gas meter built from its interface, its state and its memento.
#[derive(Debug, Clone)]
pub struct GasMeterTwin {
    /// `self.config`: the realized configuration the constructor reads its gas from.
    pub config: GasMeterConfig,
    /// `self.timestep_duration_in_s`, the step length in s from the run's simulation parameters.
    pub timestep_duration_in_s: f64,
    /// `self.watt_hours_per_step_of_one_kilogram_per_second`: Wh of one step of 1 kg/s of this meter's gas.
    pub(crate) watt_hours_per_step_of_one_kilogram_per_second: f64,
    /// The first step's four channels, or the refusal it raises at every step.
    pub(crate) wiring: Result<MeterWiring, Refusal>,
    /// `state` and `previous_state`, the memento of the two cumulative totals.
    pub(crate) state: Memento<GasMeterState>,
    /// The seven outputs `__init__` declares, bound to their positions once.
    pub(crate) outputs: GasMeterOutputs,
}

impl GasMeterTwin {
    /// `GasMeter.i_prepare_simulation`: the component prepares nothing.
    fn i_prepare_simulation(&self) {}
}

/// The post-processing methods, `Component`'s refusing defaults until the twin ports its class's own (bead
/// 4fhq.37.3).
impl hisim_postprocessing::ComponentKpis for GasMeterTwin {}

impl Component for GasMeterTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let parameters = handover.parameters()?;
        let config = GasMeterConfig::from_fields(&handover.config)?;
        config.check_gas_loadtype(&handover.component_name)?;
        let timestep_duration_in_s = parameters.seconds_per_timestep as f64;
        let factor = watt_hours_per_step_of_one_kilogram_per_second(timestep_duration_in_s, config.gas_loadtype)?;
        let state = Memento::from_initial_state(GasMeterState {
            cumulative_production_in_watt_hour: 0.0,
            cumulative_consumption_in_watt_hour: 0.0,
        });
        let outputs = GasMeterOutputs::bind(handover)?;
        let ports = handover.dynamic_ports()?;
        let wiring = MeterWiring::from_interface(handover, ports);
        let component = Self {
            config,
            timestep_duration_in_s,
            watt_hours_per_step_of_one_kilogram_per_second: factor,
            wiring,
            state,
            outputs,
        };
        component.i_prepare_simulation();
        Ok(component)
    }

    fn simulate(&mut self, _step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        let wiring = match &self.wiring {
            Ok(wiring) => wiring,
            Err(refusal) => return Err(refusal.clone()),
        };

        let mut production_in_watt_hour = python_sum(&wiring.production, inputs);
        if !wiring.production_mass_flow.is_empty() {
            production_in_watt_hour +=
                self.watt_hours_per_step_of_one_kilogram_per_second * python_sum(&wiring.production_mass_flow, inputs);
        }
        let mut consumption_uncontrolled_in_watt_hour = python_sum(&wiring.consumption_uncontrolled, inputs);
        if !wiring.consumption_mass_flow.is_empty() {
            consumption_uncontrolled_in_watt_hour +=
                self.watt_hours_per_step_of_one_kilogram_per_second * python_sum(&wiring.consumption_mass_flow, inputs);
        }

        let difference_between_production_and_consumption_in_watt_hour =
            production_in_watt_hour - consumption_uncontrolled_in_watt_hour;
        let cumulative_production_in_watt_hour =
            self.state.current.cumulative_production_in_watt_hour + production_in_watt_hour;
        let cumulative_consumption_in_watt_hour =
            self.state.current.cumulative_consumption_in_watt_hour + consumption_uncontrolled_in_watt_hour;
        let difference_in_watt_hour = difference_between_production_and_consumption_in_watt_hour;
        let gas_from_grid_in_watt_hour = if difference_in_watt_hour < 0.0 { -difference_in_watt_hour } else { 0.0 };
        let gas_to_grid_in_watt_hour = if difference_in_watt_hour > 0.0 { difference_in_watt_hour } else { 0.0 };

        outputs.set(self.outputs.gas_available, difference_between_production_and_consumption_in_watt_hour);
        outputs.set(self.outputs.gas_from_grid, gas_from_grid_in_watt_hour);
        outputs.set(self.outputs.gas_to_grid, gas_to_grid_in_watt_hour);
        outputs.set(self.outputs.gas_consumption, consumption_uncontrolled_in_watt_hour);
        outputs.set(self.outputs.gas_production, production_in_watt_hour);
        outputs.set(self.outputs.cumulative_gas_consumption, cumulative_consumption_in_watt_hour);
        outputs.set(self.outputs.cumulative_gas_production, cumulative_production_in_watt_hour);

        self.state.current.cumulative_production_in_watt_hour = cumulative_production_in_watt_hour;
        self.state.current.cumulative_consumption_in_watt_hour = cumulative_consumption_in_watt_hour;
        Ok(())
    }

    fn save_state(&mut self) {
        self.state.save();
    }

    fn restore_state(&mut self) {
        self.state.restore();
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
