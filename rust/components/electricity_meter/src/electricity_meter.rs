//! HiSim's `ElectricityMeter` of `hisim/components/electricity_meter.py`: its construction, its step,
//! `i_save_state`, `i_restore_state` and `ElectricityMeterState` in plain Rust.
//!
//! [`ElectricityMeterTwin::from_handover`] builds the whole component from the realized configuration, the run's
//! simulation parameters and its ports as wired. It mirrors `__init__`: the state starts at zero in both references,
//! the step length comes from `my_simulation_parameters`, and `DistrictNames.is_district` of the configuration's
//! building decides whether the two district outputs are declared. `i_prepare_simulation` is Python's `pass`. The
//! first step's derivation of `readings_of_channel` and of the two building-tagged subsets is done once here, from
//! `dynamic_inputs`, `input_sources` and the class's `CHANNELS`; a refusal it raises is held and raised by every
//! call of `simulate`, since Python's `readings_sorted` stays false.
//!
//! One pass sums the two electricity channels exactly rounded (`math.fsum`), converts both totals from W to Wh,
//! publishes the grid import and export in W and in Wh and adds the step's energy to two cumulative totals. Python
//! is the master: every expression keeps its operations in Python's order, including the two different differences
//! and Python's `sum` of a district meter's building feeds. The step is a pure function of the state saved at the
//! start of the timestep and of this pass's inputs; `force_convergence` changes nothing.

use hisim_component::loadtypes::{DistrictNames, EnergyBalanceCarrier, EnergyRole};
use hisim_component::numbers::fsum;
use hisim_component::{
    Component, Declaration, DynamicPorts, Fields, Handover, Memento, Outputs, Refusal, SimulationParameters,
    StateValue, Step, WireEnum,
};
use hisim_postprocessing::{CapexCostDataClass, ComponentKpis, ComponentRun, KpiEntry, OpexCostDataClass};
use serde_json::Value;

use crate::dynamic_component::{
    self, FlowTag, FlowTagOfRole, WiredInput, BUILDINGS_TAG, CONSUMPTION_UNCONTROLLED_CHANNEL,
    ELECTRICITY_CONSUMPTION_UNCONTROLLED_TAG, ELECTRICITY_PRODUCTION_TAG, PRODUCTION_CHANNEL,
};
use crate::ports::{DistrictOutputs, ElectricityMeterOutputs, NamedInput, Reading};

/// `3600` of `ElectricityMeter.i_simulate`: the seconds in one hour, for the W to Wh conversion.
pub const SECONDS_PER_HOUR: f64 = 3600.0;

/// The tags `i_simulate` searches for a district's production feeds, in Python's order.
const PRODUCTION_BUILDING_TAGS: [&str; 2] = [ELECTRICITY_PRODUCTION_TAG, BUILDINGS_TAG];
/// The tags `i_simulate` searches for a district's consumption feeds, in Python's order.
const CONSUMPTION_BUILDING_TAGS: [&str; 2] = [ELECTRICITY_CONSUMPTION_UNCONTROLLED_TAG, BUILDINGS_TAG];

/// `ComponentID`: the three serialized fields the meter's construction reads, without the reader's identity checks.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ComponentId {
    /// The component's own name, the last part of its runtime key.
    pub name: String,
    /// The building object it belongs to, `None` for a single-building run.
    pub building: Option<String>,
    /// The sub-unit of that building, `None` when the run has none.
    pub unit: Option<String>,
}

/// `ElectricityMeterConfig`: the realized configuration, read as the types its Python dataclass declares.
///
/// The configuration's reader has decoded, resolved and validated every field before the hand-over is written, so
/// the optional lifecycle costs are read as optional floats, and the identity's name and optional labels as strings.
/// Neither the identity's names nor the simulation window is checked here. Only the building decides the two district
/// outputs, as `ElectricityMeter.__init__` and `i_simulate` ask `DistrictNames.is_district` of it.
#[derive(Debug, Clone, PartialEq)]
pub struct ElectricityMeterConfig {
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
    /// Subsidy as a percentage of the investment costs, or None.
    pub subsidy_as_percentage_of_investment_costs: Option<f64>,
}

impl ElectricityMeterConfig {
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
        })
    }

    /// `lt.DistrictNames.is_district(config.component_id.building)`: whether this meter declares district outputs.
    pub fn is_district(&self) -> bool {
        DistrictNames::is_district(self.component_id.building.as_deref())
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
    /// `ElectricityMeterState`: the two totals the meter carries from step to step, in Wh, as Python declares them.
    pub struct ElectricityMeterState {
        /// Production since the run began, in Wh.
        cumulative_production_in_watt_hour: f64,
        /// Consumption since the run began, in Wh.
        cumulative_consumption_in_watt_hour: f64,
    }
}

/// The grid exchange over one step, in Wh: the `if / elif / else` of `ElectricityMeter.i_simulate`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct GridExchangeInWattHour {
    /// What the house feeds into the grid over the step, in Wh; zero for an import or a NaN balance.
    pub electricity_to_grid_in_watt_hour: f64,
    /// What the house takes from the grid over the step, in Wh; zero for an export or a NaN balance.
    pub electricity_from_grid_in_watt_hour: f64,
}

/// Return the grid import and export of one step from the Wh difference, in Wh.
///
/// The Wh difference is `production_in_watt_hour - consumption_in_watt_hour` (a negative one is an import). Zero
/// and NaN both take Python's `else` branch, which publishes 0.0 on both sides.
pub fn grid_exchange_in_watt_hour(difference_in_watt_hour: f64) -> GridExchangeInWattHour {
    if difference_in_watt_hour < 0.0 {
        return GridExchangeInWattHour {
            electricity_to_grid_in_watt_hour: 0.0,
            electricity_from_grid_in_watt_hour: -difference_in_watt_hour,
        };
    }
    if difference_in_watt_hour > 0.0 {
        return GridExchangeInWattHour {
            electricity_to_grid_in_watt_hour: difference_in_watt_hour,
            electricity_from_grid_in_watt_hour: 0.0,
        };
    }
    GridExchangeInWattHour { electricity_to_grid_in_watt_hour: 0.0, electricity_from_grid_in_watt_hour: 0.0 }
}

/// Return one channel's `math.fsum(factor * value for each reading)`, in W.
///
/// The products keep the hand-over's summation order. An exactly rounded sum turns the `-0.0` of a battery that
/// is not discharging into `+0.0`, as CPython's `math.fsum` does; a NaN reading makes the total NaN.
///
/// # Errors
/// A `ValueError` for `inf + -inf` and an `OverflowError` for an intermediate overflow of finite summands, as
/// `math.fsum` raises them.
pub fn channel_total_in_watt(readings: &[Reading], inputs: &[f64]) -> Result<f64, Refusal> {
    let products: Vec<f64> = readings.iter().map(|reading| reading.factor * reading.input.value(inputs)).collect();
    fsum(&products)
}

/// Return Python's `sum` of a district meter's building-tagged inputs, in W.
///
/// The sum starts from the int `0`, adds left to right in the hand-over's order, and needs no factor: these feeds
/// are published with the sign they carry. An empty list gives `0.0`.
pub fn building_total_in_watt(inputs_of_buildings: &[NamedInput], inputs: &[f64]) -> f64 {
    // Python's int 0 becomes +0.0 on the first addition, so 0 + -0.0 is +0.0.
    let mut total = 0.0f64;
    for input in inputs_of_buildings {
        total += input.value(inputs);
    }
    total
}

/// What `readings_of_channel` and `get_dynamic_inputs` derive from the wiring at the first step.
#[derive(Debug, Clone)]
pub struct MeterWiring {
    /// The production channel's readings, in `math.fsum`'s order.
    pub production_readings: Vec<Reading>,
    /// The consumption channel's readings, in `math.fsum`'s order.
    pub consumption_readings: Vec<Reading>,
    /// A district meter's building production feeds, in Python `sum`'s order.
    pub production_inputs_building: Vec<NamedInput>,
    /// A district meter's building consumption feeds, in Python `sum`'s order.
    pub consumption_inputs_building: Vec<NamedInput>,
}

impl MeterWiring {
    /// `i_simulate`'s first pass: derive the two channels, then the two building-tagged subsets, from the ports.
    ///
    /// Python leaves `readings_sorted` false when `readings_of_channel` refuses a wiring, so its step raises that
    /// refusal at every call. The constructor holds the `Err` unchanged for `simulate` to return.
    ///
    /// # Errors
    /// A `ValueError` refusal for the first feed whose port a meter does not read or whose role disagrees with its
    /// channel; a `ChannelDeclarationError` or a `KeyError` for an undeclared channel key.
    pub fn from_interface(handover: &Handover, ports: DynamicPorts<'_>) -> Result<Self, Refusal> {
        let wired_inputs = dynamic_component::wired_inputs(handover, ports)?;
        let production_readings = readings_of_channel(&wired_inputs, PRODUCTION_CHANNEL, &handover.component_name)?;
        let consumption_readings =
            readings_of_channel(&wired_inputs, CONSUMPTION_UNCONTROLLED_CHANNEL, &handover.component_name)?;
        let production_inputs_building = building_inputs(&wired_inputs, &PRODUCTION_BUILDING_TAGS);
        let consumption_inputs_building = building_inputs(&wired_inputs, &CONSUMPTION_BUILDING_TAGS);
        Ok(Self { production_readings, consumption_readings, production_inputs_building, consumption_inputs_building })
    }
}

/// `ElectricityMeter.readings_of_channel`: one channel's inputs and the factor each one is read with.
///
/// The port of the output an input reads decides the factor: `-1.0` for a port published with the opposite sign of
/// its role, `1.0` otherwise. An input whose output declares no energy port, or that reads nothing, is read as its
/// channel says, with `1.0`. A port of another carrier, a loss or a stored change, or an electricity port fed
/// through the other role's channel is refused with Python's message.
///
/// # Errors
/// A `ValueError` refusal for a port the meter does not read or a role disagreeing with the channel; a
/// `ChannelDeclarationError` or a `KeyError` for an undeclared channel key.
pub fn readings_of_channel(
    inputs: &[WiredInput<'_>],
    channel_key: &str,
    component_name: &str,
) -> Result<Vec<Reading>, Refusal> {
    let (role_of_channel, flow_tag_of_channel) = channel_role_and_tag(channel_key)?;
    let channel_inputs = dynamic_component::get_channel_inputs(inputs, channel_key)?;
    let mut readings = Vec::with_capacity(channel_inputs.len());
    for component_input in &channel_inputs {
        let reading = NamedInput::at(component_input.position);
        let Some(port) = component_input.source_energy_port() else {
            readings.push(Reading { input: reading, factor: 1.0 });
            continue;
        };
        let carrier = EnergyBalanceCarrier::from_wire(&port.carrier).ok_or_else(|| {
            unknown_member_refusal("EnergyBalanceCarrier", &port.carrier, &component_input.source_description())
        })?;
        let role = EnergyRole::from_wire(&port.role)
            .ok_or_else(|| unknown_member_refusal("EnergyRole", &port.role, &component_input.source_description()))?;
        let flow_tag_of_port = role.flow_tag().ok_or_else(|| {
            unread_port_refusal(
                component_name,
                &component_input.source_description(),
                carrier.python_value(),
                role.python_value(),
            )
        })?;
        if carrier != EnergyBalanceCarrier::Electricity {
            return Err(unread_port_refusal(
                component_name,
                &component_input.source_description(),
                carrier.python_value(),
                role.python_value(),
            ));
        }
        if role != role_of_channel {
            return Err(wrong_channel_refusal(
                component_name,
                &component_input.source_description(),
                role.python_value(),
                flow_tag_of_channel,
                flow_tag_of_port,
            ));
        }
        readings.push(Reading { input: reading, factor: if port.negated { -1.0 } else { 1.0 } });
    }
    Ok(readings)
}

/// `ElectricityMeter.FLOW_TAG_OF_ROLE` and the role of each declared channel.
///
/// # Errors
/// A `KeyError` refusal for a key the two dictionaries do not hold, as Python's `[channel_key]` raises.
fn channel_role_and_tag(channel_key: &str) -> Result<(EnergyRole, FlowTag), Refusal> {
    match channel_key {
        PRODUCTION_CHANNEL => Ok((EnergyRole::Production, FlowTag::ElectricityProduction)),
        CONSUMPTION_UNCONTROLLED_CHANNEL => Ok((EnergyRole::Consumption, FlowTag::ElectricityConsumptionUncontrolled)),
        other => Err(Refusal::new("KeyError", format!("'{other}'"))),
    }
}

/// The refusal of `readings_of_channel` for a port that is not electricity consumption or production.
fn unread_port_refusal(component_name: &str, feed: &str, carrier: &str, role: &str) -> Refusal {
    Refusal::value_error(format!(
        "The electricity meter '{component_name}' reads {feed}, a {carrier} {role} port. A meter reads the \
         electricity a component takes in or gives out (its CONSUMPTION and PRODUCTION ports of electricity), \
         never a loss, a stored change or another carrier."
    ))
}

/// The refusal of `readings_of_channel` for an electricity port fed through the other role's channel.
fn wrong_channel_refusal(
    component_name: &str,
    feed: &str,
    role: &str,
    channel_tag: FlowTag,
    port_tag: FlowTag,
) -> Refusal {
    Refusal::value_error(format!(
        "The electricity meter '{component_name}' reads {feed}, an electricity {role} port, as {}; its role makes \
         it {}. Feed it with that tag.",
        channel_tag.python_name(),
        port_tag.python_name()
    ))
}

/// The refusal for a typed energy port whose role or carrier names no member of its Python enum.
fn unknown_member_refusal(class_name: &str, member: &str, feed: &str) -> Refusal {
    Refusal::value_error(format!("The energy port of {feed} names no {class_name} member: {member}."))
}

/// The building-tagged inputs of one of a district meter's two sums, in `get_dynamic_inputs`' order.
fn building_inputs(inputs: &[WiredInput<'_>], tags: &[&str]) -> Vec<NamedInput> {
    dynamic_component::get_dynamic_inputs(inputs, tags).iter().map(|input| NamedInput::at(input.position)).collect()
}

/// `ElectricityMeterTwin`: one electricity meter built from its interface, its state and its memento.
#[derive(Debug, Clone)]
pub struct ElectricityMeterTwin {
    /// `self.config`: the realized configuration `i_simulate` reads the district building from.
    pub(crate) config: ElectricityMeterConfig,
    /// `self.seconds_per_timestep`, the step length in s from the run's simulation parameters.
    pub(crate) seconds_per_timestep: f64,
    /// The first step's wiring derivation, or the refusal it raises at every step.
    pub(crate) wiring: Result<MeterWiring, Refusal>,
    /// The two outputs `ElectricityMeter.__init__` declares only for a district; None for a single building.
    pub(crate) district_outputs: Option<DistrictOutputs>,
    /// `state` and `previous_state`, the memento of the two cumulative totals.
    pub(crate) state: Memento<ElectricityMeterState>,
    /// The twelve outputs every meter declares, bound to their positions once.
    pub(crate) outputs: ElectricityMeterOutputs,
}

impl ElectricityMeterTwin {
    /// `ElectricityMeter.i_prepare_simulation`: the component prepares nothing.
    fn i_prepare_simulation(&self) {}
}

/// `ElectricityMeter`'s post-processing methods (bead 4fhq.37.3). The Python class does not declare
/// `MODELS_NO_DEVICE`, so the meter reports its own entries and costs rather than taking the deviceless defaults;
/// [`crate::kpis`] holds the port of each method.
impl ComponentKpis for ElectricityMeterTwin {
    /// `get_component_kpi_entries`: the two energy, six power and two opex entries of the meter, in Python's order.
    ///
    /// # Errors
    /// Python's `UnboundLocalError` for an output the run does not hold, numpy's `ValueError` for an empty power
    /// series, or the opex's `KeyError` for a year or country the fuel table does not hold.
    fn get_component_kpi_entries(&self, run: &ComponentRun<'_>) -> Result<Vec<KpiEntry>, Refusal> {
        crate::kpis::component_kpi_entries(run)
    }

    /// `get_cost_opex`: the two grid energies, priced with the run's fuel factors.
    ///
    /// # Errors
    /// Python's `KeyError` for a year or country the fuel table does not hold, or `UnboundLocalError` for a column
    /// that is missing.
    fn get_cost_opex(&self, run: &ComponentRun<'_>) -> Result<OpexCostDataClass, Refusal> {
        crate::kpis::cost_opex(run)
    }

    /// `get_cost_capex`: one electricity meter through the shared capex helper, written back into the configuration.
    ///
    /// # Errors
    /// The shared helper's `ValueError` or `KeyError` for an unreadable configuration or an unavailable table entry.
    fn get_cost_capex(config: &mut Fields, parameters: &SimulationParameters) -> Result<CapexCostDataClass, Refusal> {
        crate::kpis::cost_capex(config, parameters)
    }
}

impl Component for ElectricityMeterTwin {
    /// `ElectricityMeter.__init__`'s declaration, from the realized configuration and the run's parameters alone.
    ///
    /// # Errors
    /// A `ValueError` refusal for a configuration field the [`Fields`] reader cannot read, as Python's constructor
    /// refuses an unreadable configuration.
    fn declare(config: &Fields, parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
        crate::declaration::declare(config, parameters)
    }

    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let parameters = handover.parameters()?;
        let config = ElectricityMeterConfig::from_fields(&handover.config)?;
        let state = Memento::from_initial_state(ElectricityMeterState {
            cumulative_production_in_watt_hour: 0.0,
            cumulative_consumption_in_watt_hour: 0.0,
        });
        let district_outputs = if config.is_district() { Some(DistrictOutputs::bind(handover)?) } else { None };
        let outputs = ElectricityMeterOutputs::bind(handover)?;
        let ports = handover.dynamic_ports()?;
        let wiring = MeterWiring::from_interface(handover, ports);
        let component = Self {
            config,
            seconds_per_timestep: parameters.seconds_per_timestep as f64,
            wiring,
            district_outputs,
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

        let production_in_watt = channel_total_in_watt(&wiring.production_readings, inputs)?;
        let consumption_uncontrolled_in_watt = channel_total_in_watt(&wiring.consumption_readings, inputs)?;

        if self.config.is_district() {
            if let Some(district) = self.district_outputs {
                let surplus = building_total_in_watt(&wiring.production_inputs_building, inputs);
                outputs.set(district.surplus_electricity_unused_to_district_ems_from_building_ems_output, surplus);
                let consumption = building_total_in_watt(&wiring.consumption_inputs_building, inputs);
                outputs.set(district.electricity_consumption_building_uncontrolled_in_watt, consumption);
            }
        }

        let difference_in_watt = production_in_watt - consumption_uncontrolled_in_watt;
        let production_in_watt_hour = production_in_watt * self.seconds_per_timestep / SECONDS_PER_HOUR;
        let consumption_in_watt_hour = consumption_uncontrolled_in_watt * self.seconds_per_timestep / SECONDS_PER_HOUR;
        let difference_in_watt_hour = production_in_watt_hour - consumption_in_watt_hour;

        let cumulative_production_in_watt_hour =
            self.state.current.cumulative_production_in_watt_hour + production_in_watt_hour;
        let cumulative_consumption_in_watt_hour =
            self.state.current.cumulative_consumption_in_watt_hour + consumption_in_watt_hour;
        let grid = grid_exchange_in_watt_hour(difference_in_watt_hour);

        // The W outputs branch on the W difference, the Wh outputs on the Wh difference; a NaN misses both.
        outputs.set(
            self.outputs.electricity_to_grid_in_watt,
            if difference_in_watt > 0.0 { difference_in_watt } else { 0.0 },
        );
        outputs.set(
            self.outputs.electricity_from_grid_in_watt,
            if difference_in_watt < 0.0 { -difference_in_watt } else { 0.0 },
        );
        outputs.set(self.outputs.electricity_production_in_watt, production_in_watt);
        outputs.set(self.outputs.electricity_consumption_uncontrolled_in_watt, consumption_uncontrolled_in_watt);
        outputs.set(self.outputs.electricity_available, difference_in_watt);
        outputs.set(self.outputs.electricity_to_and_from_grid, difference_in_watt_hour);
        outputs.set(self.outputs.electricity_to_grid, grid.electricity_to_grid_in_watt_hour);
        outputs.set(self.outputs.electricity_from_grid, grid.electricity_from_grid_in_watt_hour);
        outputs.set(self.outputs.electricity_consumption, consumption_in_watt_hour);
        outputs.set(self.outputs.electricity_production, production_in_watt_hour);
        outputs.set(self.outputs.cumulative_electricity_consumption, cumulative_consumption_in_watt_hour);
        outputs.set(self.outputs.cumulative_electricity_production, cumulative_production_in_watt_hour);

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
