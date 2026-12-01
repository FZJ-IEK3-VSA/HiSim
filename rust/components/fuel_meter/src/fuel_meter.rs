//! HiSim's `FuelMeter` of `hisim/components/fuel_meter.py`: its construction, its step, `i_save_state`,
//! `i_restore_state` and `FuelMeterState` in plain Rust.
//!
//! [`FuelMeterTwin::from_handover`] builds the whole component from the realized configuration, the run's simulation
//! parameters and its ports as wired. It mirrors `__init__`: the fuel and the two constants its reports read come off
//! the configuration, an unmetered carrier is refused with Python's `ValueError`, the state starts at zero in both
//! references, the step length comes from `my_simulation_parameters`, and `i_prepare_simulation` is Python's `pass`.
//! The first step's derivation of `consumption_uncontrolled_inputs` from `get_channel_inputs` is done once here, from
//! `dynamic_inputs`, `input_sources` and the class's `CHANNELS`; a refusal it raises is held and raised by every call
//! of `simulate`, since Python raises it where its step asks for the channel.
//!
//! One pass sums the channel with Python 3.11's built-in `sum` (the integer 0 plus every value, left to right, in the
//! channel's order), adds the state's cumulative total and publishes the step's and the cumulative consumption. Python
//! is the master: the additions keep Python's order, and `force_convergence` changes nothing. The step is a pure
//! function of the state saved at the start of the timestep and of this pass's inputs.

use hisim_component::{
    Component, DynamicPorts, Fields, Handover, Memento, Outputs, Refusal, SimulationParameters, StateValue, Step,
};
use serde_json::Value;

use crate::dynamic_component::{self, CONSUMPTION_UNCONTROLLED_CHANNEL};
use crate::loadtypes::LoadTypes;
use crate::ports::{FuelMeterOutputs, NamedInput};

/// `ComponentID`: the three serialized fields of the configuration's structured identity.
///
/// The reader decoded and validated the identity before the hand-over was written, so this holds its parts without
/// repeating its rules. The component's runtime name is the hand-over's `component_name`, which Python writes from
/// the same identity; the parts are kept for the reports and for a reader of the derived configuration.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ComponentId {
    /// The component's own name.
    pub name: String,
    /// The building object it belongs to, `None` for a single-building run.
    pub building: Option<String>,
    /// The sub-unit of that building, `None` when the run has none.
    pub unit: Option<String>,
}

/// `FuelMeterConfig`: the realized configuration, read as the types its Python dataclass declares.
///
/// The reader decoded, resolved and validated every field before the hand-over was written, so the fuel is read with
/// `Fields::wire_enum` and the two optional constants as optional floats. Neither the identity's names nor the run's
/// window is checked here; the one check this component makes is its own `__init__`'s list of four carriers.
#[derive(Debug, Clone, PartialEq)]
pub struct FuelMeterConfig {
    /// `component_id`: the structured identity of this component.
    pub component_id: ComponentId,
    /// The carrier this meter accounts.
    pub fuel_loadtype: LoadTypes,
    /// Lower heating value the legacy OPEX report reads, in kWh per litre; `None` for district heat.
    pub heating_value_of_fuel_in_kwh_per_liter: Option<f64>,
    /// Fuel density the legacy OPEX report reads, in kg per m3; `None` for district heat.
    pub fuel_density_in_kg_per_m3: Option<f64>,
}

impl FuelMeterConfig {
    /// Read every realized configuration field with `hisim_component::Fields`, in the dataclass's order.
    ///
    /// # Errors
    /// A `ValueError` refusal if a field is missing or does not have the type Python declares for it; the enum's
    /// reader names the spellings its decoder accepts.
    pub fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        let component_id = fields.fields("component_id")?;
        Ok(Self {
            component_id: ComponentId {
                name: component_id.str("name")?.to_string(),
                building: optional_str(&component_id, "building")?,
                unit: optional_str(&component_id, "unit")?,
            },
            fuel_loadtype: fields.wire_enum::<LoadTypes>("fuel_loadtype")?,
            heating_value_of_fuel_in_kwh_per_liter: fields.optional_f64("heating_value_of_fuel_in_kwh_per_liter")?,
            fuel_density_in_kg_per_m3: fields.optional_f64("fuel_density_in_kg_per_m3")?,
        })
    }

    /// `FuelMeter.__init__`'s check that the configured carrier is one this meter measures.
    ///
    /// # Errors
    /// A `ValueError` refusal with Python's message, naming the configured carrier and the four accepted ones.
    pub fn check_fuel(&self, component_name: &str) -> Result<(), Refusal> {
        if self.fuel_loadtype.is_metered_fuel() {
            return Ok(());
        }
        Err(Refusal::value_error(format!(
            "FuelMeter {component_name} has invalid fuel loadtype: {}. Either use {}, {}, {} or {} or add new \
             fuel_type (except gas or electricity, for those there are already meters available)",
            self.fuel_loadtype.python_display(),
            LoadTypes::Oil.python_display(),
            LoadTypes::Pellets.python_display(),
            LoadTypes::WoodChips.python_display(),
            LoadTypes::DistrictHeating.python_display(),
        )))
    }
}

/// Read a nullable string of the realized configuration; `null` is Python's `None`, and an absent label is the
/// identity's `None` default.
///
/// `hisim_component::Fields` has no reader for an optional string, so this crate holds the one it needs. It still goes
/// through `Fields::value`, whose refusal names a missing key.
///
/// # Errors
/// A `ValueError` refusal if the key holds neither a string nor `null`.
fn optional_str(fields: &Fields, key: &str) -> Result<Option<String>, Refusal> {
    if !fields.contains(key) {
        return Ok(None);
    }
    match fields.value(key)? {
        Value::Null => Ok(None),
        value => value.as_str().map(|text| Some(text.to_string())).ok_or_else(|| {
            Refusal::value_error(format!("The configuration's component_id.{key} should be a string or null."))
        }),
    }
}

hisim_component::state_record! {
    /// `FuelMeterState`: the one total the meter carries from step to step, in Wh, declared a float in Python.
    pub struct FuelMeterState {
        /// Fuel energy consumed since the run began, in Wh; `__init__` sets the int 0 into this float field.
        cumulative_consumption_in_watt_hour: f64,
    }
}

/// What the first step derives from the wiring: the inputs of `consumption_uncontrolled`, in summation order.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ConsumptionChannel {
    /// The channel's inputs, bound to their positions and connection flags once.
    pub inputs: Vec<NamedInput>,
}

impl ConsumptionChannel {
    /// `i_simulate`'s first pass: look the one declared channel up in the ports as wired.
    ///
    /// Python derives this at `timestep == 0` and keeps the list for the run. The constructor holds a refusal of the
    /// derivation unchanged for `simulate` to raise, so it is raised at the step and not at construction.
    ///
    /// # Errors
    /// A `ValueError` refusal if a grown input is not named among the hand-over's inputs or has no source or
    /// connection flag; a `ChannelDeclarationError` for a key the class does not declare.
    pub fn from_interface(handover: &Handover, ports: DynamicPorts<'_>) -> Result<Self, Refusal> {
        let wired_inputs = dynamic_component::wired_inputs(handover, ports)?;
        let channel_inputs = dynamic_component::get_channel_inputs(&wired_inputs, CONSUMPTION_UNCONTROLLED_CHANNEL)?;
        Ok(Self { inputs: channel_inputs.iter().map(|input| input.port).collect() })
    }
}

/// Python 3.11's built-in `sum` of a list of input values, in Wh.
///
/// It starts from the integer 0 and adds every value left to right in plain floating point; Python 3.12's compensated
/// float `sum` and `math.fsum` would give different bits. An empty channel gives `0.0`, and a lone `-0.0` gives
/// `+0.0`. An infinity passes through and `inf + -inf` is NaN, as Python's float arithmetic has it.
pub fn python_sum(inputs: &[NamedInput], values: &[f64]) -> f64 {
    let mut total = 0.0f64;
    for input in inputs {
        total += input.value(values);
    }
    total
}

/// `FuelMeterTwin`: one fuel meter built from its interface, its state and its memento.
#[derive(Debug, Clone)]
pub struct FuelMeterTwin {
    /// `self.config`: the realized configuration, whose constants only the Python reports read.
    pub config: FuelMeterConfig,
    /// `self.my_simulation_parameters`: the run's parameters `__init__` keeps.
    pub my_simulation_parameters: SimulationParameters,
    /// `self.seconds_per_timestep`, the step length in s from the run's simulation parameters.
    pub seconds_per_timestep: i64,
    /// The first step's channel derivation, or the refusal it raises at every step.
    pub consumption_uncontrolled_inputs: Result<ConsumptionChannel, Refusal>,
    /// `state` and `previous_state`, the memento of the cumulative consumption.
    pub state: Memento<FuelMeterState>,
    /// The two outputs `__init__` declares, bound to their positions once.
    pub outputs: FuelMeterOutputs,
}

impl FuelMeterTwin {
    /// `FuelMeter.i_prepare_simulation`: the component prepares nothing.
    fn i_prepare_simulation(&self) {}
}

/// The post-processing methods, `Component`'s refusing defaults until the twin ports its class's own (bead
/// 4fhq.37.3).
impl hisim_postprocessing::ComponentKpis for FuelMeterTwin {}

impl Component for FuelMeterTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let parameters = handover.parameters()?;
        let config = FuelMeterConfig::from_fields(&handover.config)?;
        config.check_fuel(&handover.component_name)?;
        let state = Memento::from_initial_state(FuelMeterState { cumulative_consumption_in_watt_hour: 0.0 });
        let outputs = FuelMeterOutputs::bind(handover)?;
        let ports = handover.dynamic_ports()?;
        let consumption_uncontrolled_inputs = ConsumptionChannel::from_interface(handover, ports);
        let component = Self {
            config,
            my_simulation_parameters: parameters.clone(),
            seconds_per_timestep: parameters.seconds_per_timestep,
            consumption_uncontrolled_inputs,
            state,
            outputs,
        };
        component.i_prepare_simulation();
        Ok(component)
    }

    fn simulate(&mut self, _step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        let channel = match &self.consumption_uncontrolled_inputs {
            Ok(channel) => channel,
            Err(refusal) => return Err(refusal.clone()),
        };

        let consumption_uncontrolled_in_watt_hour = python_sum(&channel.inputs, inputs);
        let cumulative_consumption_in_watt_hour =
            self.state.current.cumulative_consumption_in_watt_hour + consumption_uncontrolled_in_watt_hour;

        outputs.set(self.outputs.heat_consumption, consumption_uncontrolled_in_watt_hour);
        outputs.set(self.outputs.cumulative_consumption, cumulative_consumption_in_watt_hour);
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
