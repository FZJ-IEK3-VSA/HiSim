//! `hisim/components/heat_distribution_system.py`'s whole `HeatDistribution` component in plain Rust: the water
//! circuit between a heat generator (or a buffer) and the rooms.
//!
//! [`HeatDistributionTwin`] mirrors `__init__`, `build()`, `i_prepare_simulation`, `i_simulate`, `i_save_state` and
//! `i_restore_state`. Its constructor reads the realized [`HeatDistributionConfig`] with [`Fields`], the run's
//! simulation parameters and the ports as wired; [`HeatDistributionConstruction`] derives the design flow, the pump,
//! the position's flow behaviour, the water constants and the initial state, with Python's two configuration
//! refusals. The hand-over's scalar attributes, state paths, state kinds and extras are not read.
//! [`HeatDistributionSystemState`] lives in a [`Memento`]. The two heat-exchange functions are pure: one relaxes the
//! circuit's water towards the room by free convection while no water moves, the other exchanges the building's
//! demand with the flowing water and clamps the return at the room. The position decides whether the circuit pumps
//! its own design flow, whether the requested part-load ratio scales the flow and heat, and whether the published
//! temperatures and power are this pass's or the state's from the step before.
//!
//! Every expression keeps Python's order of operations, including Python's `max` and `min` from
//! [`hisim_component::numbers`]. The step ignores `force_convergence`; `i_prepare_simulation` is Python's `pass`.

use std::f64::consts::PI;

use hisim_component::loadtypes::LoadTypes;
use hisim_component::numbers::{py_float_repr, py_max, py_min};
use hisim_component::{
    Component, Declaration, Fields, Handover, Memento, Outputs, Refusal, SimulationParameters, StateRecord, StateValue,
    Step,
};
use hisim_postprocessing::{CapexCostDataClass, ComponentKpis, ComponentRun, KpiEntry, OpexCostDataClass};

use crate::configuration::PhysicsConfig;
use crate::heating_curve::HeatDistributionSystemType;
use crate::part_load::PartLoadCommand;
use crate::ports::{HeatDistributionInputs, HeatDistributionOutputs};

/// `40 / 1000`: the screed's thickness above the pipes, in m (assumption 1 of the Python method).
const HEIGHT_OF_SCREED_IN_METER: f64 = 40.0 / 1000.0;
/// The screed's thermal conductivity, in W/(m K), of the Python method's source 1.
const THERMAL_CONDUCTIVITY_SCREED_IN_WATT_PER_METER_PER_KELVIN: f64 = 1.4;
/// The screed-to-air heat transfer coefficient, in W/(m² K), of the Python method's assumption 3.
const HEAT_TRANSFER_COEFFICIENT_SCREED_TO_AIR_IN_WATT_PER_SQUARE_METER_PER_KELVIN: f64 = 5.8;
/// `16 / 1000`: the pipe's inner diameter, in m, of IEA Annex 38 Task 44.
const INNER_PIPE_DIAMETER_IN_METER: f64 = 16.0 / 1000.0;
/// `(16 + 2) / 1000`: the pipe's outer diameter, in m, with its 2 mm wall.
const OUTER_PIPE_DIAMETER_IN_METER: f64 = (16.0 + 2.0) / 1000.0;
/// `8.8`: the pipe length per conditioned floor area, in m/m², of the Python method's assumption 1.
const PIPE_LENGTH_PER_FLOOR_AREA_IN_METER_PER_SQUARE_METER: f64 = 8.8;
/// The divisor of the circular pipe's cross-section formula, `pi d² / 4`.
const CIRCLE_AREA_DIVISOR: f64 = 4.0;
/// `0.01`: the fraction of its difference to the room the water drifts while the valve is shut but water moves.
const TEMPERATURE_DRIFT_TOWARDS_ROOM_FRACTION: f64 = 0.01;
/// `HeatDistribution.__init__`'s initial circuit water temperature, in °C (Python writes the int `21`).
const INITIAL_WATER_TEMPERATURE_IN_CELSIUS: f64 = 21.0;
/// `HeatDistribution.__init__`'s initial signed delivered power, in W (Python writes the int `0`).
const INITIAL_THERMAL_POWER_DELIVERED_IN_WATT: f64 = 0.0;

hisim_component::python_enum! {
    /// `PositionHotWaterStorageInSystemSetup`: where the space-heating buffer stands, by the member's name.
    ///
    /// Only `PARALLEL` changes what the step publishes and whether it reads a requested part-load ratio; `__init__`
    /// also derives `pumps_its_design_flow` from the position, as `POSITIONS_PUMPING_THE_DESIGN_FLOW` states.
    pub enum PositionHotWaterStorageInSystemSetup = "PositionHotWaterStorageInSystemSetup" {
        Parallel = ("PARALLEL", "PARALLEL", ["PARALLEL"]),
        Series = ("SERIES", "SERIES", ["SERIES"]),
        NoStorageMassFlowFromHeatGenerator = ("NO_STORAGE_MASS_FLOW_FROM_HEAT_GENERATOR", "NO_STORAGE_MASS_FLOW_FROM_HEAT_GENERATOR", ["NO_STORAGE_MASS_FLOW_FROM_HEAT_GENERATOR"]),
        NoStorageMassFlowFix = ("NO_STORAGE_MASS_FLOW_FIX", "NO_STORAGE_MASS_FLOW_FIX", ["NO_STORAGE_MASS_FLOW_FIX"]),
    }
}

impl PositionHotWaterStorageInSystemSetup {
    /// Whether the position is `PARALLEL`, the one behind a buffer.
    pub fn is_parallel(self) -> bool {
        self == Self::Parallel
    }
}

/// `HeatDistribution.POSITIONS_PUMPING_THE_DESIGN_FLOW`: the positions whose circuit moves its own design flow.
const POSITIONS_PUMPING_THE_DESIGN_FLOW: [PositionHotWaterStorageInSystemSetup; 2] =
    [PositionHotWaterStorageInSystemSetup::Parallel, PositionHotWaterStorageInSystemSetup::NoStorageMassFlowFix];

/// The scalar attributes of `HeatDistribution` the step computes with after `__init__` and `build()`.
///
/// The constructor derives them from the configuration and the run's simulation parameters, not from Python's
/// prepared attributes.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct HeatDistributionProperties {
    /// `absolute_conditioned_floor_area_in_m2`: the rooms' floor area, in m².
    pub absolute_conditioned_floor_area_in_m2: f64,
    /// `specific_heat_capacity_of_water_in_joule_per_kilogram_per_celsius`: water's `c`, in J/(kg °C).
    pub specific_heat_capacity_of_water_in_joule_per_kilogram_per_celsius: f64,
    /// `density_of_water_in_kg_per_m3`: water's density, in kg/m³.
    pub density_of_water_in_kg_per_m3: f64,
    /// `my_simulation_parameters.seconds_per_timestep`: the step length, in s, a Python `int`.
    pub seconds_per_timestep: i64,
}

impl HeatDistributionProperties {
    /// `HeatDistribution.__init__`'s configuration reads and `build`: the area from the configuration, water's two
    /// constants from `PhysicsConfig` and the step length from the run's simulation parameters.
    ///
    /// # Errors
    /// A `ValueError` refusal if water is not a carrier `PhysicsConfig` holds a row for.
    pub fn from_config(config: &HeatDistributionConfig, parameters: &SimulationParameters) -> Result<Self, Refusal> {
        let water = PhysicsConfig::get_properties_for_energy_carrier(LoadTypes::Water)?;
        Ok(Self {
            absolute_conditioned_floor_area_in_m2: config.absolute_conditioned_floor_area_in_m2,
            specific_heat_capacity_of_water_in_joule_per_kilogram_per_celsius: water
                .specific_heat_capacity_in_joule_per_kg_per_kelvin,
            density_of_water_in_kg_per_m3: water.density_in_kg_per_m3,
            seconds_per_timestep: parameters.seconds_per_timestep,
        })
    }
}

hisim_component::state_record! {
    /// `HeatDistributionSystemState`: the circuit's inlet and return temperatures and the heat it delivered, between steps.
    ///
    /// Python declares all three float, although `__init__` starts the power with the int `0`; the Rust record states
    /// the float kind the Python dataclass declares, so `get_state` and `set_state` need no kinds from the hand-over.
    pub struct HeatDistributionSystemState {
        /// `water_output_temperature_in_celsius`: the circuit's return temperature, in °C.
        water_output_temperature_in_celsius: f64,
        /// `water_input_temperature_in_celsius`: the circuit's supply temperature, in °C.
        water_input_temperature_in_celsius: f64,
        /// `thermal_power_delivered_in_watt`: the signed heat the circuit delivered, in W.
        thermal_power_delivered_in_watt: f64,
    }
}

/// `HeatDistributionConfig`: the realized fields of the configuration class, read as the types it declares.
///
/// Python's reader has decoded and validated the identity, resolved every sized field and mapped the enums before the
/// hand-over is written. The component reads its own name from the hand-over's `component_name`.
#[derive(Debug, Clone, PartialEq)]
pub struct HeatDistributionConfig {
    /// `heating_system`: the resolved emitter type.
    pub heating_system: HeatDistributionSystemType,
    /// `water_mass_flow_rate_in_kg_per_second`: the circuit's design flow, in kg/s.
    pub water_mass_flow_rate_in_kg_per_second: f64,
    /// `absolute_conditioned_floor_area_in_m2`: the rooms' floor area, in m².
    pub absolute_conditioned_floor_area_in_m2: f64,
    /// `cooling_enabled`: whether the controller may command cooling.
    pub cooling_enabled: bool,
    /// `position_hot_water_storage_in_system`: where the buffer stands.
    pub position_hot_water_storage_in_system: PositionHotWaterStorageInSystemSetup,
    /// `pumps_the_distribution_loop`: the wiring's statement of who pumps.
    pub pumps_the_distribution_loop: bool,
}

impl HeatDistributionConfig {
    /// Read the realized configuration in the dataclass's field order, each field as the type it declares.
    ///
    /// # Errors
    /// A `ValueError` refusal for a missing or mistyped field, or for an enum spelling that names no member.
    pub fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        Ok(Self {
            heating_system: fields.wire_enum::<HeatDistributionSystemType>("heating_system")?,
            water_mass_flow_rate_in_kg_per_second: fields.f64_or_nan("water_mass_flow_rate_in_kg_per_second")?,
            absolute_conditioned_floor_area_in_m2: fields.f64_or_nan("absolute_conditioned_floor_area_in_m2")?,
            cooling_enabled: fields.bool("cooling_enabled")?,
            position_hot_water_storage_in_system: fields
                .wire_enum::<PositionHotWaterStorageInSystemSetup>("position_hot_water_storage_in_system")?,
            pumps_the_distribution_loop: fields.bool("pumps_the_distribution_loop")?,
        })
    }
}

/// What `HeatDistribution.__init__` derives from its resolved configuration and the run's parameters.
#[derive(Debug, Clone, PartialEq)]
pub struct HeatDistributionConstruction {
    /// `self.heating_distribution_system_water_mass_flow_rate_in_kg_per_second`: `concrete(config.flow)`, in kg/s.
    pub design_mass_flow_in_kg_per_second: f64,
    /// `self.cooling_enabled`: `concrete(config.cooling_enabled)`.
    pub cooling_enabled: bool,
    /// `self.position_hot_water_storage_in_system`.
    pub position: PositionHotWaterStorageInSystemSetup,
    /// `self.pumps_its_design_flow`: whether the position belongs to `POSITIONS_PUMPING_THE_DESIGN_FLOW`.
    pub pumps_its_design_flow: bool,
    /// `self.pump.design_mass_flow_in_kg_per_second` where Python creates a `ConstantFlowPump`, else `None`.
    pub pump_design_mass_flow_in_kg_per_second: Option<f64>,
    /// `self.declares_energy_ports`: only `PARALLEL` publishes this step's heat on the buffer's temperature.
    pub declares_energy_ports: bool,
    /// `build()`'s water constants, the configuration's floor area and the run's step length.
    pub properties: HeatDistributionProperties,
    /// `self.state` and `self.previous_state` as `__init__` leaves them, before the first save or step.
    pub state: Memento<HeatDistributionSystemState>,
}

impl HeatDistributionConstruction {
    /// `HeatDistribution.__init__` and `build`: read the configuration's values, derive the pump, make the two
    /// configuration checks, read water's properties and initialize both state records.
    ///
    /// `i_prepare_simulation` is `pass`, so this is the component's whole preparation. `PhysicsConfig` and the
    /// `FluidLoop` flags that the step never reads are still derived in Python's order: the flag check comes before
    /// the design-flow check, and `build()` comes after both.
    ///
    /// # Errors
    /// A `ValueError` refusal for a pumping flag the position contradicts or a pumping design flow that is not
    /// above 0 kg/s, each with Python's message.
    pub fn from_config(
        config: &HeatDistributionConfig,
        parameters: &SimulationParameters,
        component_name: &str,
    ) -> Result<Self, Refusal> {
        let design_mass_flow_in_kg_per_second = config.water_mass_flow_rate_in_kg_per_second;
        let cooling_enabled = config.cooling_enabled;
        let position = config.position_hot_water_storage_in_system;
        let pumps_its_design_flow = POSITIONS_PUMPING_THE_DESIGN_FLOW.contains(&position);
        refuse_a_pumping_flag_the_position_contradicts(
            config.pumps_the_distribution_loop,
            pumps_its_design_flow,
            position,
            component_name,
        )?;
        refuse_a_design_flow_that_moves_no_water(
            pumps_its_design_flow,
            design_mass_flow_in_kg_per_second,
            position,
            component_name,
        )?;
        let pump_design_mass_flow_in_kg_per_second =
            if pumps_its_design_flow { Some(design_mass_flow_in_kg_per_second) } else { None };
        let declares_energy_ports = position.is_parallel();
        Ok(Self {
            design_mass_flow_in_kg_per_second,
            cooling_enabled,
            position,
            pumps_its_design_flow,
            pump_design_mass_flow_in_kg_per_second,
            declares_energy_ports,
            properties: HeatDistributionProperties::from_config(config, parameters)?,
            state: initial_memento(),
        })
    }
}

/// `HeatDistribution.refuse_a_pumping_flag_the_position_contradicts`: the flag must agree with the position.
///
/// # Errors
/// A `ValueError` refusal naming the stated flag, the position, what the position does and the flag to set.
fn refuse_a_pumping_flag_the_position_contradicts(
    stated: bool,
    pumps_its_design_flow: bool,
    position: PositionHotWaterStorageInSystemSetup,
    component_name: &str,
) -> Result<(), Refusal> {
    if stated != pumps_its_design_flow {
        let behaviour =
            if pumps_its_design_flow { "pumps its design flow" } else { "runs on the flow its heat generator pumps" };
        return Err(Refusal::value_error(format!(
            "{component_name}: pumps_the_distribution_loop is {}, but at position {} the circuit {behaviour}; set pumps_the_distribution_loop: {}.",
            python_flag_text(stated),
            position.name(),
            python_flag_text(pumps_its_design_flow)
        )));
    }
    Ok(())
}

/// `HeatDistribution.refuse_a_design_flow_that_moves_no_water`: a circuit pumping its own flow needs flow > 0.
///
/// Python writes `<= 0`, so a NaN would pass this check; a strict-JSON configuration cannot carry one, but the
/// comparison keeps Python's spelling. A circuit that reads its generator's flow does not check its design flow.
///
/// # Errors
/// A `ValueError` refusal naming the flow and the position where the circuit pumps it itself.
fn refuse_a_design_flow_that_moves_no_water(
    pumps_its_design_flow: bool,
    design_flow_in_kg_per_second: f64,
    position: PositionHotWaterStorageInSystemSetup,
    component_name: &str,
) -> Result<(), Refusal> {
    if pumps_its_design_flow && design_flow_in_kg_per_second <= 0.0 {
        return Err(Refusal::value_error(format!(
            "{component_name}: water_mass_flow_rate_in_kg_per_second is {} kg/s, but at position {} the heat distribution system pumps this design flow itself, so it must be above 0 kg/s; a circuit without flow delivers no heat to the building.",
            py_float_repr(design_flow_in_kg_per_second),
            position.name()
        )));
    }
    Ok(())
}

/// `str(flag).lower()` as Python's configuration refusals spell a bool.
fn python_flag_text(flag: bool) -> &'static str {
    if flag {
        "true"
    } else {
        "false"
    }
}

/// `HeatDistribution.__init__`'s `state` and `state.self_copy()` into `previous_state`, at 21 °C and 0 W.
fn initial_memento() -> Memento<HeatDistributionSystemState> {
    let initial = HeatDistributionSystemState {
        water_output_temperature_in_celsius: INITIAL_WATER_TEMPERATURE_IN_CELSIUS,
        water_input_temperature_in_celsius: INITIAL_WATER_TEMPERATURE_IN_CELSIUS,
        thermal_power_delivered_in_watt: INITIAL_THERMAL_POWER_DELIVERED_IN_WATT,
    };
    Memento::from_initial_state(initial)
}

/// The keyword-only argument of `determine_water_temperature_input_output_effective_thermal_power_without_mass_flow`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct NoMassFlowRequest {
    /// The room temperature at the start of the step, in °C.
    pub residence_temperature_in_celsius: f64,
}

/// The keyword-only arguments of `determine_water_temperature_output_after_heat_exchange_with_building_and_effective_thermal_power`.
///
/// The demand's field keeps the Python parameter's spelling, `theoretical_thermal_buiding_demand_in_watt`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct HeatExchangeRequest {
    /// The circuit's mass flow, in kg/s.
    pub water_mass_flow_in_kg_per_second: f64,
    /// The circuit's supply temperature, in °C.
    pub water_temperature_input_in_celsius: f64,
    /// The building's demand, in W, negative while cooling.
    pub theoretical_thermal_buiding_demand_in_watt: f64,
    /// The room temperature at the start of the step, in °C.
    pub residence_temperature_in_celsius: f64,
}

/// The two values the heat exchange with the building returns: the circuit's return, in °C, and its heat, in W.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct HeatExchangeResult {
    /// The circuit's return temperature, in °C.
    pub water_temperature_output_in_celsius: f64,
    /// The signed heat the circuit delivered, in W.
    pub thermal_power_delivered_effective_in_watt: f64,
}

/// The three values `i_simulate` computes in a pass, in the order Python's local variables hold them.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CircuitStep {
    /// The supply temperature read in this pass, or the relaxed inlet while no water moves, in °C.
    pub water_temperature_input_in_celsius: f64,
    /// The return temperature of this pass, in °C.
    pub water_temperature_output_in_celsius: f64,
    /// The heat the circuit delivered in this pass, in W, before the part-load ratio scales it.
    pub thermal_power_delivered_in_watt: f64,
}

/// The inputs and flow of one pass that decide which heat-exchange branch the step takes.
#[derive(Debug, Clone, Copy, PartialEq)]
struct PassConditions {
    /// The controller's valve state.
    state_controller: f64,
    /// The building's demand, in W.
    theoretical_thermal_building_demand_in_watt: f64,
    /// The room temperature, in °C.
    residence_temperature_in_celsius: f64,
    /// The mass flow of this pass, in kg/s.
    water_mass_flow_rate_in_kg_per_second: f64,
    /// Whether the circuit's own pump stands because the valve is shut.
    pump_stands: bool,
}

/// Python's float `/` of two values, which raises `ZeroDivisionError` on an exact zero denominator.
///
/// The step's divisions all use Python floats; Rust's division would quietly give an infinity or a NaN where Python
/// stops the step. `hisim-component` has no such helper, so the twin keeps it here.
///
/// # Errors
/// A `ZeroDivisionError` refusal if the denominator is `0.0` (of either sign).
fn py_div(numerator: f64, denominator: f64) -> Result<f64, Refusal> {
    if denominator == 0.0 {
        return Err(Refusal::new(
            "ZeroDivisionError",
            format!("float division by zero: {} / {}", py_float_repr(numerator), py_float_repr(denominator)),
        ));
    }
    Ok(numerator / denominator)
}

/// `HeatDistribution.determine_water_temperature_input_output_effective_thermal_power_without_mass_flow`: relax the
/// circuit's water and its delivered heat towards the room by free convection, in °C and W.
///
/// The pipe's inner volume and outer surface give the water's time constant; `exp(-dt / tau)` decays the difference
/// of each of the state's three values from the room. Python calls `np.exp` three times with the same argument and
/// computes the square of the inner diameter with `** 2`; `std::f64::consts::PI` and a multiplication by itself
/// keep those operations in their order. A last-bit difference of `exp` is left to the harness's tolerance.
///
/// # Errors
/// A `ZeroDivisionError` refusal where Python's division by a zero pipe surface or time constant raises one.
pub fn determine_water_temperature_input_output_effective_thermal_power_without_mass_flow(
    request: &NoMassFlowRequest,
    properties: &HeatDistributionProperties,
    state: &HeatDistributionSystemState,
) -> Result<CircuitStep, Refusal> {
    let heat_resistance_coefficient_hds_pipe_to_air = HEIGHT_OF_SCREED_IN_METER
        / THERMAL_CONDUCTIVITY_SCREED_IN_WATT_PER_METER_PER_KELVIN
        + 1.0 / HEAT_TRANSFER_COEFFICIENT_SCREED_TO_AIR_IN_WATT_PER_SQUARE_METER_PER_KELVIN;
    let length_of_hds_pipe =
        PIPE_LENGTH_PER_FLOOR_AREA_IN_METER_PER_SQUARE_METER * properties.absolute_conditioned_floor_area_in_m2;
    let inner_volume_of_hds =
        (PI / CIRCLE_AREA_DIVISOR) * (INNER_PIPE_DIAMETER_IN_METER * INNER_PIPE_DIAMETER_IN_METER) * length_of_hds_pipe;
    let outer_surface_of_hds_pipe = PI * OUTER_PIPE_DIAMETER_IN_METER * length_of_hds_pipe;
    let mass_of_water_in_hds = inner_volume_of_hds * properties.density_of_water_in_kg_per_m3;
    let time_constant_hds = (mass_of_water_in_hds
        * properties.specific_heat_capacity_of_water_in_joule_per_kilogram_per_celsius)
        * py_div(heat_resistance_coefficient_hds_pipe_to_air, outer_surface_of_hds_pipe)?;
    let decay = py_div(-(properties.seconds_per_timestep as f64), time_constant_hds)?.exp();
    let residence = request.residence_temperature_in_celsius;
    Ok(CircuitStep {
        water_temperature_input_in_celsius: residence
            + ((state.water_input_temperature_in_celsius - residence) * decay),
        water_temperature_output_in_celsius: residence
            + ((state.water_output_temperature_in_celsius - residence) * decay),
        thermal_power_delivered_in_watt: state.thermal_power_delivered_in_watt * decay,
    })
}

/// `HeatDistribution.determine_water_temperature_output_after_heat_exchange_with_building_and_effective_thermal_power`:
/// return the circuit's return temperature, in °C, and its signed heat, in W.
///
/// The return is `T_in - Q / (m c)`, clamped at the room with Python's `max` while heating and `min` while cooling;
/// a supply on the wrong side of the room exchanges nothing, and a demand of zero leaves the supply unchanged. Any
/// other demand, a NaN, is refused.
///
/// # Errors
/// A `ValueError` refusal for a demand that is neither `> 0`, `< 0` nor `== 0`, or a `ZeroDivisionError` refusal
/// where Python's division by a zero `m c` raises one.
pub fn determine_water_temperature_output_after_heat_exchange_with_building_and_effective_thermal_power(
    request: &HeatExchangeRequest,
    properties: &HeatDistributionProperties,
) -> Result<HeatExchangeResult, Refusal> {
    let mut water_temperature_output_in_celsius = request.water_temperature_input_in_celsius
        - py_div(
            request.theoretical_thermal_buiding_demand_in_watt,
            request.water_mass_flow_in_kg_per_second
                * properties.specific_heat_capacity_of_water_in_joule_per_kilogram_per_celsius,
        )?;
    let demand = request.theoretical_thermal_buiding_demand_in_watt;
    let input = request.water_temperature_input_in_celsius;
    let residence = request.residence_temperature_in_celsius;
    let heat_capacity_flow = properties.specific_heat_capacity_of_water_in_joule_per_kilogram_per_celsius
        * request.water_mass_flow_in_kg_per_second;
    let thermal_power_delivered_effective_in_watt;
    if demand > 0.0 {
        if input > residence {
            water_temperature_output_in_celsius = py_max(water_temperature_output_in_celsius, residence);
            thermal_power_delivered_effective_in_watt =
                heat_capacity_flow * (input - water_temperature_output_in_celsius);
        } else {
            water_temperature_output_in_celsius = input;
            thermal_power_delivered_effective_in_watt = 0.0;
        }
    } else if demand < 0.0 {
        if input < residence {
            water_temperature_output_in_celsius = py_min(water_temperature_output_in_celsius, residence);
            thermal_power_delivered_effective_in_watt =
                heat_capacity_flow * (input - water_temperature_output_in_celsius);
        } else {
            water_temperature_output_in_celsius = input;
            thermal_power_delivered_effective_in_watt = 0.0;
        }
    } else if demand == 0.0 {
        water_temperature_output_in_celsius = input;
        thermal_power_delivered_effective_in_watt = 0.0;
    } else {
        return Err(Refusal::value_error(format!(
            "Theoretical thermal demand has unacceptable value here {}.",
            py_float_repr(demand)
        )));
    }
    Ok(HeatExchangeResult { water_temperature_output_in_celsius, thermal_power_delivered_effective_in_watt })
}

/// `HeatDistribution.pump_stopped_by_the_valve`: whether the controller's shut valve stops the circuit's own pump.
pub fn pump_stopped_by_the_valve(valve_state: f64) -> bool {
    valve_state == 0.0
}

/// `HeatDistribution`: the component's configuration-derived values, step, state and ports.
#[derive(Debug, Clone)]
pub struct HeatDistributionTwin {
    /// The step's constants, derived once from the configuration and the run's parameters.
    properties: HeatDistributionProperties,
    /// Where the buffer stands, which decides the flow, the ratio and the published values.
    position: PositionHotWaterStorageInSystemSetup,
    /// `cooling_enabled`: whether the controller may command cooling (State -1).
    cooling_enabled: bool,
    /// `self.pump.design_mass_flow_in_kg_per_second` where the circuit has its own pump, `None` otherwise.
    pump_design_mass_flow_in_kg_per_second: Option<f64>,
    /// `self.state` and `self.previous_state`, copied by save and restore.
    state: Memento<HeatDistributionSystemState>,
    /// The component's inputs, bound to their positions.
    inputs: HeatDistributionInputs,
    /// The component's outputs, bound to their positions.
    outputs: HeatDistributionOutputs,
    /// `self.part_load_command`: the requested ratio's input and the actual ratio's output.
    part_load_command: PartLoadCommand,
}

/// `HeatDistribution`'s post-processing methods (bead 4fhq.37.3). The Python class does not declare
/// `MODELS_NO_DEVICE`, so the circuit reports its entries and its costs rather than taking the deviceless defaults;
/// [`crate::kpis`] holds the port of each method.
impl ComponentKpis for HeatDistributionTwin {
    /// `get_component_kpi_entries`: the delivered heat's energy entry, then the nine flow, return and difference
    /// temperature entries, in Python's order.
    ///
    /// # Errors
    /// Python's `ValueError` of `np.max` for a missing temperature series.
    fn get_component_kpi_entries(&self, run: &ComponentRun<'_>) -> Result<Vec<KpiEntry>, Refusal> {
        crate::kpis::component_kpi_entries(run)
    }

    /// `get_cost_opex`: zero energy costs and the capital costs' maintenance over the simulated period.
    ///
    /// # Errors
    /// The refusal of the capital costs that `self.calc_maintenance_cost()` reads.
    fn get_cost_opex(&self, run: &ComponentRun<'_>) -> Result<OpexCostDataClass, Refusal> {
        crate::kpis::cost_opex::<Self>(run)
    }

    /// `get_cost_capex`: the emitter's device costs per square metre of conditioned floor area, written back into the
    /// configuration.
    ///
    /// # Errors
    /// Python's `ConfigSizingError` for an unresolved floor area, `ValueError` for an unknown emitter, or the shared
    /// capex helper's refusal of the configuration or the device cost table.
    fn get_cost_capex(config: &mut Fields, parameters: &SimulationParameters) -> Result<CapexCostDataClass, Refusal> {
        crate::kpis::cost_capex(config, parameters)
    }
}

impl Component for HeatDistributionTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let parameters = handover.parameters()?;
        let config = HeatDistributionConfig::from_fields(&handover.config)?;
        let construction = HeatDistributionConstruction::from_config(&config, parameters, &handover.component_name)?;
        let inputs = HeatDistributionInputs::bind(handover)?;
        let outputs = HeatDistributionOutputs::bind(handover)?;
        // Python declares its ports and part-load command after `build()` and the state, and prepares nothing more.
        Self::i_prepare_simulation();
        Ok(Self {
            properties: construction.properties,
            position: construction.position,
            cooling_enabled: construction.cooling_enabled,
            pump_design_mass_flow_in_kg_per_second: construction.pump_design_mass_flow_in_kg_per_second,
            state: construction.state,
            inputs,
            outputs,
            part_load_command: PartLoadCommand {
                requested_ratio: inputs.requested_ratio,
                actual_ratio: outputs.actual_ratio,
            },
        })
    }

    /// `HeatDistribution.__init__`'s declaration, from the realized configuration and the run's simulation
    /// parameters alone.
    ///
    /// # Errors
    /// A refusal of the same Python exception class as `__init__` for a configuration it refuses, and a `ValueError`
    /// for a field the configuration reader cannot read.
    fn declare(config: &Fields, parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
        crate::declaration::declare(config, parameters)
    }

    fn simulate(&mut self, step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        let state_controller = self.inputs.state.value(inputs);
        if state_controller == -1.0 && !self.cooling_enabled {
            return Err(Refusal::value_error(format!(
                "The controller commands cooling (State -1) in timestep {}, but cooling is not enabled in this heat distribution system.",
                step.timestep
            )));
        }
        let theoretical_thermal_building_demand_in_watt = self.inputs.theoretical_thermal_building_demand.value(inputs);
        let residence_temperature_in_celsius = self.inputs.residence_temperature_input.value(inputs);

        // The flow comes first: a pump that stands carries no water, the circuit's own pump its design flow, and a
        // circuit without one the flow its generator pumps.
        let pump_stands =
            self.pump_design_mass_flow_in_kg_per_second.is_some() && pump_stopped_by_the_valve(state_controller);
        let mut water_mass_flow_rate_in_kg_per_second = if pump_stands {
            0.0
        } else if let Some(design_mass_flow) = self.pump_design_mass_flow_in_kg_per_second {
            design_mass_flow
        } else {
            self.inputs.water_mass_flow_rate_hp_in_kg_per_second.value(inputs)
        };
        let conditions = PassConditions {
            state_controller,
            theoretical_thermal_building_demand_in_watt,
            residence_temperature_in_celsius,
            water_mass_flow_rate_in_kg_per_second,
            pump_stands,
        };
        let mut circuit = self.circuit_of_pass(inputs, &conditions)?;

        let mut actual_ratio = if water_mass_flow_rate_in_kg_per_second > 0.0 { 1.0 } else { 0.0 };
        if self.position.is_parallel() && water_mass_flow_rate_in_kg_per_second > 0.0 {
            actual_ratio = self.part_load_command.requested_ratio(inputs)?;
            water_mass_flow_rate_in_kg_per_second *= actual_ratio;
            circuit.thermal_power_delivered_in_watt *= actual_ratio;
        }
        self.part_load_command.publish_actual_ratio(outputs, actual_ratio)?;

        // Behind a buffer the published record is this pass's; elsewhere it is the state as the pass found it.
        let published = if self.position.is_parallel() {
            HeatDistributionSystemState {
                water_output_temperature_in_celsius: circuit.water_temperature_output_in_celsius,
                water_input_temperature_in_celsius: circuit.water_temperature_input_in_celsius,
                thermal_power_delivered_in_watt: circuit.thermal_power_delivered_in_watt,
            }
        } else {
            self.state.current.clone()
        };
        self.publish(outputs, &published, water_mass_flow_rate_in_kg_per_second);

        self.state.current.water_output_temperature_in_celsius = circuit.water_temperature_output_in_celsius;
        self.state.current.water_input_temperature_in_celsius = circuit.water_temperature_input_in_celsius;
        self.state.current.thermal_power_delivered_in_watt = circuit.thermal_power_delivered_in_watt;
        Ok(())
    }

    fn save_state(&mut self) {
        self.state.save();
    }

    fn restore_state(&mut self) {
        self.state.restore();
    }

    fn get_state(&self) -> Vec<(String, StateValue)> {
        let mut entries = Vec::with_capacity(2 * HeatDistributionSystemState::FIELDS.len());
        self.state.push_entries(&mut entries);
        entries
    }

    fn set_state(&mut self, path: &str, value: &StateValue) -> Result<(), Refusal> {
        self.state.set(path, value)?;
        Ok(())
    }
}

impl HeatDistributionTwin {
    /// `HeatDistribution.i_prepare_simulation`: `pass`; `__init__`'s `build()` is the whole preparation.
    fn i_prepare_simulation() {}

    /// The three values of one pass: no water while the pump stands, free convection at an exact zero flow, or the
    /// supply and a heat exchange, a 1 % drift or a refusal according to the valve state.
    ///
    /// The branch order is Python's. A NaN or unknown valve state is not refused while no water moves: both the
    /// pump-standing and the zero-flow branches come before the valve state is examined.
    ///
    /// # Errors
    /// A `ValueError` refusal for an unknown valve state or a NaN demand, or a `ZeroDivisionError` refusal from one
    /// of the heat-exchange functions' divisions.
    fn circuit_of_pass(&self, inputs: &[f64], conditions: &PassConditions) -> Result<CircuitStep, Refusal> {
        if conditions.pump_stands {
            let water_temperature_input_in_celsius = self.inputs.water_temperature_input.value(inputs);
            return Ok(CircuitStep {
                water_temperature_input_in_celsius,
                water_temperature_output_in_celsius: water_temperature_input_in_celsius,
                thermal_power_delivered_in_watt: 0.0,
            });
        }
        if conditions.water_mass_flow_rate_in_kg_per_second == 0.0 {
            return determine_water_temperature_input_output_effective_thermal_power_without_mass_flow(
                &NoMassFlowRequest { residence_temperature_in_celsius: conditions.residence_temperature_in_celsius },
                &self.properties,
                &self.state.current,
            );
        }
        let water_temperature_input_in_celsius = self.inputs.water_temperature_input.value(inputs);
        let (water_temperature_output_in_celsius, thermal_power_delivered_in_watt) =
            if conditions.state_controller == 1.0 || conditions.state_controller == -1.0 {
                let exchange =
                    determine_water_temperature_output_after_heat_exchange_with_building_and_effective_thermal_power(
                        &HeatExchangeRequest {
                            water_mass_flow_in_kg_per_second: conditions.water_mass_flow_rate_in_kg_per_second,
                            water_temperature_input_in_celsius,
                            theoretical_thermal_buiding_demand_in_watt: conditions
                                .theoretical_thermal_building_demand_in_watt,
                            residence_temperature_in_celsius: conditions.residence_temperature_in_celsius,
                        },
                        &self.properties,
                    )?;
                (exchange.water_temperature_output_in_celsius, exchange.thermal_power_delivered_effective_in_watt)
            } else if conditions.state_controller == 0.0 {
                (
                    water_temperature_input_in_celsius
                        + TEMPERATURE_DRIFT_TOWARDS_ROOM_FRACTION
                            * (conditions.residence_temperature_in_celsius - water_temperature_input_in_celsius),
                    0.0,
                )
            } else {
                return Err(Refusal::value_error("unknown hds controller mode"));
            };
        Ok(CircuitStep {
            water_temperature_input_in_celsius,
            water_temperature_output_in_celsius,
            thermal_power_delivered_in_watt,
        })
    }

    /// The seven ordinary outputs of `i_simulate`, from the published state record and this pass's mass flow.
    ///
    /// `ActualPartLoadRatio` is set by `PartLoadCommand.publish_actual_ratio` before these. Python's `max` keeps the
    /// first argument on a tie and does no NaN handling, so the heating and cooling parts use [`py_max`].
    fn publish(&self, outputs: &mut Outputs, published: &HeatDistributionSystemState, water_mass_flow: f64) {
        let ports = self.outputs;
        outputs.set(ports.water_temperature_inlet, published.water_input_temperature_in_celsius);
        outputs.set(ports.water_temperature_outlet, published.water_output_temperature_in_celsius);
        outputs.set(
            ports.water_temperature_difference,
            published.water_input_temperature_in_celsius - published.water_output_temperature_in_celsius,
        );
        outputs.set(ports.thermal_power_delivered, published.thermal_power_delivered_in_watt);
        outputs.set(ports.heat_delivered, py_max(0.0, published.thermal_power_delivered_in_watt));
        outputs.set(ports.heat_drawn_for_cooling, py_max(0.0, -published.thermal_power_delivered_in_watt));
        outputs.set(ports.water_mass_flow, water_mass_flow);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use hisim_component::Outputs;
    use serde_json::{json, Value};

    /// The whole-component hand-over fixture: a January week at 900 s, behind a buffer.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// Water's specific heat capacity, J/(kg K): 0.5 kg/s carries 0.5 × 4180 = 2090 W/K, so 20 900 W cools it by
    /// exactly 10 K.
    const WATER_C: f64 = 4180.0; // source: hisim/hydronics.py, `Water.SPECIFIC_HEAT_J_PER_KG_K`
    /// Water's density, kg/m³, the other property `build` reads for the free-convection time constant.
    const WATER_RHO: f64 = 992.0; // source: hisim/hydronics.py, `Water.DENSITY_KG_PER_M3`
    /// The heat capacity flow of the tests' round 0.5 kg/s circuit, W/K.
    const HALF_KG_PER_SECOND_HEAT_CAPACITY_FLOW: f64 = 0.5 * WATER_C;

    /// The step constants of one circuit, as `HeatDistribution.build` derives them from `PhysicsConfig`.
    fn properties(seconds_per_timestep: i64, absolute_conditioned_floor_area_in_m2: f64) -> HeatDistributionProperties {
        let water = PhysicsConfig::get_properties_for_energy_carrier(LoadTypes::Water).expect("water's properties");
        HeatDistributionProperties {
            absolute_conditioned_floor_area_in_m2,
            specific_heat_capacity_of_water_in_joule_per_kilogram_per_celsius: water
                .specific_heat_capacity_in_joule_per_kg_per_kelvin,
            density_of_water_in_kg_per_m3: water.density_in_kg_per_m3,
            seconds_per_timestep,
        }
    }

    /// The free-convection decay factor `exp(-dt / tau)`, worked out from the law the method implements.
    ///
    /// The method forms `tau = (m c) (R / A)` with `m c = (pi/4) d_i² L rho c`, `A = pi d_o L` and
    /// `R = h/lambda + 1/alpha`. Both `pi` and the pipe length `L = 8.8 area` cancel, so
    /// `tau = d_i² rho c R / (4 d_o)`: the decay depends on the step length but not on the floor area.
    fn free_convection_decay(seconds_per_timestep: i64) -> f64 {
        let screed_thickness = 0.04; // source: the Python method's assumption 1, 40 / 1000 m
        let screed_conductivity = 1.4; // source: the Python method's source 1, W/(m K)
        let screed_to_air = 5.8; // source: the Python method's assumption 3, W/(m² K)
        let inner_diameter = 0.016; // source: the Python method, IEA Annex 38 Task 44, 16 / 1000 m
        let outer_diameter = 0.018; // source: the Python method, IEA Annex 38 Task 44, (16 + 2) / 1000 m
        let resistance = screed_thickness / screed_conductivity + 1.0 / screed_to_air;
        let time_constant = inner_diameter * inner_diameter * WATER_RHO * WATER_C * resistance / (4.0 * outer_diameter);
        (-(seconds_per_timestep as f64) / time_constant).exp()
    }

    /// One heat-exchange call with the water constants the component reads, in W and °C.
    fn exchange(demand: f64, input: f64, residence: f64, flow: f64) -> Result<HeatExchangeResult, Refusal> {
        determine_water_temperature_output_after_heat_exchange_with_building_and_effective_thermal_power(
            &HeatExchangeRequest {
                water_mass_flow_in_kg_per_second: flow,
                water_temperature_input_in_celsius: input,
                theoretical_thermal_buiding_demand_in_watt: demand,
                residence_temperature_in_celsius: residence,
            },
            &properties(900, 150.0),
        )
    }

    /// One free-convection call with a positive pipe length, in °C and W.
    fn free_convection(seconds: i64, area: f64, room: f64, previous: &HeatDistributionSystemState) -> CircuitStep {
        determine_water_temperature_input_output_effective_thermal_power_without_mass_flow(
            &NoMassFlowRequest { residence_temperature_in_celsius: room },
            &properties(seconds, area),
            previous,
        )
        .expect("a finite time constant")
    }

    /// The hand-over fixture as a JSON value, for a test to change its configuration or parameters.
    fn example_json() -> Value {
        serde_json::from_str(EXAMPLE).expect("a hand-over")
    }

    /// Parse a whole-component hand-over's JSON value.
    fn parse(value: &Value) -> Handover {
        Handover::parse(&value.to_string()).expect("parses")
    }

    /// What the constructor derives from a hand-over's configuration and simulation parameters.
    fn construction_of(value: &Value) -> HeatDistributionConstruction {
        let handover = parse(value);
        let config = HeatDistributionConfig::from_fields(&handover.config).expect("a resolved configuration");
        HeatDistributionConstruction::from_config(
            &config,
            handover.parameters().expect("parameters"),
            &handover.component_name,
        )
        .expect("a valid configuration")
    }

    /// The refusal `from_handover` gives for a configuration or an interface Python would not accept.
    fn refusal_of(value: &Value) -> Refusal {
        HeatDistributionTwin::from_handover(&parse(value)).expect_err("a refusal")
    }

    /// A state record from the three values Python's dataclass holds.
    fn state(output: f64, input: f64, power: f64) -> HeatDistributionSystemState {
        HeatDistributionSystemState {
            water_output_temperature_in_celsius: output,
            water_input_temperature_in_celsius: input,
            thermal_power_delivered_in_watt: power,
        }
    }

    /// Two floats agree bit for bit, or both are NaN: the operation-order tests need the exact bits.
    fn assert_same(got: f64, expected: f64, what: &str) {
        if expected.is_nan() || got.is_nan() {
            assert!(got.is_nan() && expected.is_nan(), "{what}: {got:?} against {expected:?}");
        } else {
            assert_eq!(got.to_bits(), expected.to_bits(), "{what}: {got:?} against {expected:?}");
        }
    }

    /// Two floats agree to the last few bits: an `exp` and a cancellation of `pi` and the pipe length can differ
    /// from the method's explicit products in the last bit.
    fn assert_close(got: f64, expected: f64, what: &str) {
        assert!((got - expected).abs() <= 1e-12 * expected.abs().max(1.0), "{what}: {got:?} against {expected:?}");
    }

    /// A hand-over like the fixture, with the configuration's position, pumping flag and cooling decision
    /// changed. The flag must agree with the position, as Python's first configuration check requires.
    fn handover_with(position: &str, pumps_the_distribution_loop: bool, cooling_enabled: bool) -> Handover {
        let mut json = example_json();
        json["config"]["position_hot_water_storage_in_system"] = json!(position);
        json["config"]["pumps_the_distribution_loop"] = json!(pumps_the_distribution_loop);
        json["config"]["cooling_enabled"] = json!(cooling_enabled);
        parse(&json)
    }

    /// A hand-over behind a buffer whose own pump moves exactly `flow` kg/s, for the part-load-ratio tests.
    fn handover_with_design_flow(flow: f64) -> Handover {
        let mut json = example_json();
        json["config"]["water_mass_flow_rate_in_kg_per_second"] = json!(flow);
        parse(&json)
    }

    /// One ordinary step's inputs, with the named values overridden.
    fn inputs_with(handover: &Handover, overrides: &[(&str, f64)]) -> Vec<f64> {
        let mut values = vec![0.0; handover.input_names.len()];
        for (name, value) in [
            ("State", 1.0),
            ("TheoreticalThermalBuildingDemand", 2000.0),
            ("ResidenceTemperatureIndoorAir", 20.0),
            ("WaterTemperatureInput", 40.0),
            ("WaterMassFlowInput", 0.3),
            ("RequestedPartLoadRatio", 1.0),
        ] {
            let index = handover.input_names.iter().position(|candidate| candidate == name).expect("declared");
            values[index] = value;
        }
        for (name, value) in overrides {
            let index = handover.input_names.iter().position(|candidate| candidate == *name).expect("declared");
            values[index] = *value;
        }
        values
    }

    /// One call of the twin, from a fresh component of the given hand-over.
    fn outputs_of(handover: &Handover, overrides: &[(&str, f64)]) -> Result<Outputs, Refusal> {
        let mut twin = HeatDistributionTwin::from_handover(handover).expect("builds");
        let mut outputs = Outputs::new(handover.output_names.len());
        twin.simulate(Step { timestep: 0, force_convergence: false }, &inputs_with(handover, overrides), &mut outputs)?;
        Ok(outputs)
    }

    /// The value of one output of a call.
    fn value_of(handover: &Handover, outputs: &Outputs, name: &str) -> f64 {
        let index = handover.output_names.iter().position(|candidate| candidate == name).expect("declared");
        outputs.values()[index].expect("set in every step")
    }

    /// A positive demand cools the water by `Q / (m c)` and delivers `m c (T_in - T_out)`; a supply that is not
    /// warmer than the room cannot heat it at all. A swapped sign, a missing subtraction or a missing zero-power
    /// branch would fail here.
    #[test]
    fn heating_cools_the_water_by_the_demand_and_delivers_m_c_delta_t() {
        assert_eq!(properties(900, 150.0).specific_heat_capacity_of_water_in_joule_per_kilogram_per_celsius, WATER_C);
        // 0.5 kg/s of water (c_p 4180 J/(kg K)) cooled from 40 °C to 30 °C delivers 0.5 × 4180 × 10 = 20 900 W.
        let demand = 10.0 * HALF_KG_PER_SECOND_HEAT_CAPACITY_FLOW;
        let result = exchange(demand, 40.0, 20.0, 0.5).expect("a heating demand");
        assert_eq!(result.water_temperature_output_in_celsius, 30.0);
        assert_eq!(result.thermal_power_delivered_effective_in_watt, demand);
        assert!(result.water_temperature_output_in_celsius >= 20.0, "the return never crosses the room");
        for supply in [20.0, 16.0] {
            let result = exchange(demand, supply, 20.0, 0.5).expect("a heating demand");
            assert_eq!(result.water_temperature_output_in_celsius, supply, "supply {supply}");
            assert_eq!(result.thermal_power_delivered_effective_in_watt, 0.0, "supply {supply}");
        }
    }

    /// A heating demand above what the flow carries, including an infinity and a huge finite one, is clamped at the
    /// room: the return stays at 20 °C and the delivered power is `m c (40 - 20) = 41 800 W`. A missing `max`
    /// would publish a return below the room and a power above the water's heat.
    #[test]
    fn a_heating_demand_above_what_the_flow_carries_is_clamped_at_the_room() {
        let carried = HALF_KG_PER_SECOND_HEAT_CAPACITY_FLOW * (40.0 - 20.0);
        for demand in [2.0 * carried, 1e6, 1.7e308, f64::INFINITY] {
            let result = exchange(demand, 40.0, 20.0, 0.5).expect("a heating demand");
            assert_eq!(result.water_temperature_output_in_celsius, 20.0, "demand {demand}");
            assert_eq!(result.thermal_power_delivered_effective_in_watt, carried, "demand {demand}");
        }
    }

    /// A negative demand warms the water by `|Q| / (m c)` and delivers the negative of `m c (T_out - T_in)`; a
    /// supply that is not colder than the room cannot cool. A cooling branch that clamped with `max`, or one that
    /// returned a positive power, would fail here.
    #[test]
    fn cooling_warms_the_water_and_draws_negative_power() {
        let demand = -10.0 * HALF_KG_PER_SECOND_HEAT_CAPACITY_FLOW;
        let result = exchange(demand, 0.0, 20.0, 0.5).expect("a cooling demand");
        assert_eq!(result.water_temperature_output_in_celsius, 10.0);
        assert_eq!(result.thermal_power_delivered_effective_in_watt, demand);
        assert!(result.water_temperature_output_in_celsius <= 20.0, "the return never crosses the room");
        for supply in [20.0, 25.0] {
            let result = exchange(demand, supply, 20.0, 0.5).expect("a cooling demand");
            assert_eq!(result.water_temperature_output_in_celsius, supply, "supply {supply}");
            assert_eq!(result.thermal_power_delivered_effective_in_watt, 0.0, "supply {supply}");
        }
    }

    /// A cooling demand above what the flow carries, including an infinity, is clamped at the room: from 10 °C the
    /// water can take `m c (20 - 10) = 20 900 W`. A missing `min` would publish a return above the room.
    #[test]
    fn a_cooling_demand_above_what_the_flow_carries_is_clamped_at_the_room() {
        let carried = HALF_KG_PER_SECOND_HEAT_CAPACITY_FLOW * (10.0 - 20.0);
        for demand in [2.0 * carried, -1e6, -1.7e308, f64::NEG_INFINITY] {
            let result = exchange(demand, 10.0, 20.0, 0.5).expect("a cooling demand");
            assert_eq!(result.water_temperature_output_in_celsius, 20.0, "demand {demand}");
            assert_eq!(result.thermal_power_delivered_effective_in_watt, carried, "demand {demand}");
        }
    }

    /// Zero demand of either sign takes Python's `== 0` branch: the water keeps its supply temperature and the
    /// delivered power is exactly zero, even though the division by `m c` was still performed.
    #[test]
    fn zero_demand_of_either_sign_gives_zero_power_and_no_temperature_change() {
        for demand in [0.0, -0.0] {
            let result = exchange(demand, 40.0, 20.0, 0.5).expect("a zero demand");
            assert_eq!(result.water_temperature_output_in_celsius, 40.0);
            assert_same(result.thermal_power_delivered_effective_in_watt, 0.0, "zero power");
        }
    }

    /// Python divides `Q / (m c)` in that order and recomputes `c m (T_in - T_out)` from the rounded return; it
    /// does not return the demand. With 2000 W and 0.35 kg/s the two division orders differ by one ulp, and the
    /// recomputed power differs from 2000 W. A rearranged expression would publish other bits; the harness
    /// compares those bits with Python live.
    #[test]
    fn the_exchange_keeps_pythons_operation_order() {
        let (demand, flow, supply) = (2000.0, 0.35, 40.0);
        let python_division = demand / (flow * WATER_C);
        let one_factor_at_a_time = demand / WATER_C / flow;
        assert_ne!(python_division.to_bits(), one_factor_at_a_time.to_bits(), "the order shows in the bits");
        let expected_return = supply - python_division;
        let expected_power = (WATER_C * flow) * (supply - expected_return);
        let result = exchange(demand, supply, 20.0, flow).expect("a heating demand");
        assert_same(result.water_temperature_output_in_celsius, expected_return, "return");
        assert_same(result.thermal_power_delivered_effective_in_watt, expected_power, "power");
        assert_ne!(result.thermal_power_delivered_effective_in_watt, demand, "the power is recomputed");
    }

    /// A subnormal demand is still `> 0`, so it takes the heating branch; with a subnormal flow Python divides
    /// first (`Q / (m c) = 1 / 4180` K) and recomputes the power from the rounded return, which rounds back to
    /// the same subnormal. A branch that treated a tiny value as zero, or a power taken straight from the demand,
    /// would fail.
    #[test]
    fn a_subnormal_demand_takes_the_heating_branch() {
        let subnormal = f64::from_bits(1);
        let expected_return = 40.0 - subnormal / (subnormal * WATER_C);
        let expected_power = (WATER_C * subnormal) * (40.0 - expected_return);
        let result = exchange(subnormal, 40.0, 20.0, subnormal).expect("a subnormal demand");
        assert_same(result.water_temperature_output_in_celsius, expected_return, "return");
        assert_same(result.thermal_power_delivered_effective_in_watt, expected_power, "power");
        assert!(result.thermal_power_delivered_effective_in_watt > 0.0, "the heating branch");
        assert_eq!(result.thermal_power_delivered_effective_in_watt, subnormal, "4180 subnormal units of flow");
    }

    /// A NaN temperature fails every comparison, so both valve-side branches exchange nothing; an infinite supply
    /// stays infinite, but `c m (inf - inf)` is NaN; an infinite room fails `input > room`, so heating stops.
    /// A comparison rewritten with `<=`, or a power that skipped `inf - inf`, would publish a finite value here.
    #[test]
    fn non_finite_temperatures_take_the_branches_of_the_comparisons() {
        for demand in [20_900.0, -20_900.0] {
            let result = exchange(demand, f64::NAN, 20.0, 0.5).expect("a NaN supply");
            assert!(result.water_temperature_output_in_celsius.is_nan(), "demand {demand}");
            assert_eq!(result.thermal_power_delivered_effective_in_watt, 0.0, "demand {demand}");
        }
        let result = exchange(20_900.0, f64::INFINITY, 20.0, 0.5).expect("an infinite supply");
        assert_eq!(result.water_temperature_output_in_celsius, f64::INFINITY);
        assert!(result.thermal_power_delivered_effective_in_watt.is_nan(), "inf - inf");
        let result = exchange(20_900.0, 40.0, f64::INFINITY, 0.5).expect("an infinite room");
        assert_eq!(result.water_temperature_output_in_celsius, 40.0);
        assert_eq!(result.thermal_power_delivered_effective_in_watt, 0.0);
    }

    /// A NaN demand is none of `> 0`, `< 0` and `== 0`; the last `else` of the Python method refuses it. A
    /// NaN-special case that silently delivered zero power would hide a broken controller input.
    #[test]
    fn heat_exchange_refuses_a_nan_demand() {
        let error = exchange(f64::NAN, 40.0, 20.0, 0.5).expect_err("a NaN demand");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("unacceptable value here nan"), "{error}");
    }

    /// Python's float division by zero raises where Rust's would give an infinity: a zero pipe surface, a zero
    /// heat capacity flow and a zero mass flow all stop the step with `ZeroDivisionError` rather than publishing
    /// a non-finite temperature.
    #[test]
    fn a_zero_denominator_refuses_as_python_does() {
        let mut properties = properties(900, 0.0);
        let error = determine_water_temperature_input_output_effective_thermal_power_without_mass_flow(
            &NoMassFlowRequest { residence_temperature_in_celsius: 20.0 },
            &properties,
            &state(30.0, 35.0, 2500.0),
        )
        .expect_err("a floor area of zero gives no pipe surface");
        assert_eq!(error.class_name, "ZeroDivisionError");
        assert!(error.message.contains("float division by zero"), "{error}");

        properties.specific_heat_capacity_of_water_in_joule_per_kilogram_per_celsius = 0.0;
        let error = determine_water_temperature_output_after_heat_exchange_with_building_and_effective_thermal_power(
            &HeatExchangeRequest {
                water_mass_flow_in_kg_per_second: 0.35,
                water_temperature_input_in_celsius: 40.0,
                theoretical_thermal_buiding_demand_in_watt: 2000.0,
                residence_temperature_in_celsius: 20.0,
            },
            &properties,
        )
        .expect_err("a zero heat capacity flow");
        assert_eq!(error.class_name, "ZeroDivisionError");
        assert!(error.message.contains("float division by zero"), "{error}");

        for flow in [0.0, -0.0] {
            let error = exchange(2000.0, 40.0, 20.0, flow).expect_err("a zero mass flow");
            assert_eq!(error.class_name, "ZeroDivisionError");
            assert!(error.message.contains("float division by zero"), "{error}");
        }
    }

    /// Free convection relaxes all three state values towards the room by the same `exp(-dt / tau)` factor, where
    /// `tau` is worked out in [`free_convection_decay`] from the pipe's geometry. A decay applied to only one
    /// field, a decay away from the room, or a wrong power of the step length would fail here.
    #[test]
    fn free_convection_decays_all_three_state_values_towards_the_room() {
        let (seconds, area, room) = (900, 150.0, 20.0);
        let previous = state(30.0, 35.0, 2500.0);
        let decay = free_convection_decay(seconds);
        assert!(decay > 0.0 && decay < 1.0, "exp(-dt/tau) is a fraction, got {decay}");
        let result = free_convection(seconds, area, room, &previous);
        assert_close(result.water_temperature_input_in_celsius, room + (35.0 - room) * decay, "relaxed inlet");
        assert_close(result.water_temperature_output_in_celsius, room + (30.0 - room) * decay, "relaxed return");
        assert_close(result.thermal_power_delivered_in_watt, 2500.0 * decay, "decayed power");
        assert_close((result.water_temperature_input_in_celsius - room) / (35.0 - room), decay, "inlet ratio");
        assert_close((result.water_temperature_output_in_celsius - room) / (30.0 - room), decay, "return ratio");
        assert_close(result.thermal_power_delivered_in_watt / 2500.0, decay, "power ratio");
        assert!(result.water_temperature_input_in_celsius > room && result.water_temperature_input_in_celsius < 35.0);
        assert!(result.water_temperature_output_in_celsius > room && result.water_temperature_output_in_celsius < 30.0);
        assert!(result.thermal_power_delivered_in_watt > 0.0 && result.thermal_power_delivered_in_watt < 2500.0);

        // The initial state of a 60 s step: one degree above the room, no heat. Both temperatures decay alike.
        let initial = state(21.0, 21.0, 0.0);
        let short_decay = free_convection_decay(60);
        let result = free_convection(60, 40.0, 20.0, &initial);
        assert_close(result.water_temperature_input_in_celsius, 20.0 + short_decay, "short inlet");
        assert_close(result.water_temperature_output_in_celsius, 20.0 + short_decay, "short return");
        assert_eq!(result.thermal_power_delivered_in_watt, 0.0, "zero power stays zero");

        // A colder return and a negative (cooling) power decay towards the room and zero by the same factor.
        let cold = state(-5.0, 80.0, -10_000.0);
        let long_decay = free_convection_decay(3600);
        let result = free_convection(3600, 400.0, 22.0, &cold);
        assert_close(result.water_temperature_input_in_celsius, 22.0 + (80.0 - 22.0) * long_decay, "warm inlet");
        assert_close(result.water_temperature_output_in_celsius, 22.0 + (-5.0 - 22.0) * long_decay, "cold return");
        assert_close(result.thermal_power_delivered_in_watt, -10_000.0 * long_decay, "negative power");
        assert!(result.thermal_power_delivered_in_watt < 0.0 && result.thermal_power_delivered_in_watt > -10_000.0);
    }

    /// `exp(-dt / tau)` squares when the step doubles and is exactly 1 at zero seconds, so a zero-length step
    /// leaves every state value unchanged. A decay linear in the step length would fail the square.
    #[test]
    fn free_convection_decay_squares_with_a_doubled_step_and_is_one_at_zero_seconds() {
        let previous = state(30.0, 35.0, 2500.0);
        let room = 20.0;
        let factor = |seconds: i64| {
            let result = free_convection(seconds, 150.0, room, &previous);
            (result.water_temperature_input_in_celsius - room) / (35.0 - room)
        };
        let one_step = factor(900);
        let two_steps = factor(1800);
        assert_close(two_steps, one_step * one_step, "exp(-2 dt/tau) = exp(-dt/tau)^2");
        let zero = free_convection(0, 150.0, room, &previous);
        assert_eq!(zero.water_temperature_input_in_celsius, 35.0);
        assert_eq!(zero.water_temperature_output_in_celsius, 30.0);
        assert_eq!(zero.thermal_power_delivered_in_watt, 2500.0);
    }

    /// The pipe length `8.8 area` multiplies both the water's heat capacity and the pipe surface, so it cancels
    /// from `tau`: two floor areas give the same decay. A time constant that kept the area in only one of the
    /// two products would give different results; an area of zero is refused in [`a_zero_denominator_refuses_as_python_does`].
    #[test]
    fn free_convection_decay_does_not_depend_on_the_floor_area() {
        let previous = state(30.0, 35.0, 2500.0);
        let small = free_convection(900, 40.0, 20.0, &previous);
        let large = free_convection(900, 400.0, 20.0, &previous);
        assert_close(small.water_temperature_input_in_celsius, large.water_temperature_input_in_celsius, "inlet");
        assert_close(small.water_temperature_output_in_celsius, large.water_temperature_output_in_celsius, "return");
        assert_close(small.thermal_power_delivered_in_watt, large.thermal_power_delivered_in_watt, "power");
    }

    /// A state already at the room with zero delivered power stays there at any step length: every difference the
    /// decay multiplies is zero. A relaxation that added the room twice would move the water.
    #[test]
    fn free_convection_leaves_a_state_at_the_room_alone() {
        let at_room = state(20.0, 20.0, 0.0);
        let result = free_convection(3600, 150.0, 20.0, &at_room);
        assert_eq!(result.water_temperature_input_in_celsius, 20.0);
        assert_eq!(result.water_temperature_output_in_celsius, 20.0);
        assert_eq!(result.thermal_power_delivered_in_watt, 0.0);
    }

    /// An infinite room with an infinite state value gives `inf + (inf - inf) * decay = NaN`, and a NaN power
    /// times the same finite decay stays NaN. A form that dropped the difference from the room would publish an
    /// infinity instead of Python's NaN.
    #[test]
    fn free_convection_carries_non_finite_values_as_python_does() {
        let decay = free_convection_decay(900);
        assert!(decay > 0.0 && decay < 1.0, "the decay multiplying the differences is finite");
        let result = determine_water_temperature_input_output_effective_thermal_power_without_mass_flow(
            &NoMassFlowRequest { residence_temperature_in_celsius: f64::INFINITY },
            &properties(900, 150.0),
            &state(f64::NEG_INFINITY, f64::INFINITY, f64::NAN),
        )
        .expect("no refusal for non-finite values");
        assert!(result.water_temperature_input_in_celsius.is_nan(), "inf + (inf - inf) * decay");
        assert!(result.water_temperature_output_in_celsius.is_nan(), "inf + (-inf - inf) * decay");
        assert!(result.thermal_power_delivered_in_watt.is_nan(), "nan * decay");
    }

    /// A pump stops exactly at a zero valve state, of either sign; a subnormal, an infinity or a NaN state is not
    /// zero and keeps it running. A range test around zero would stop the pump for the subnormal.
    #[test]
    fn the_pump_stops_only_at_a_zero_valve_state() {
        for valve in [0.0, -0.0] {
            assert!(pump_stopped_by_the_valve(valve), "{valve}");
        }
        for valve in [1.0, -1.0, 0.5, f64::from_bits(1), f64::INFINITY, f64::NAN] {
            assert!(!pump_stopped_by_the_valve(valve), "{valve}");
        }
    }

    /// Every refusal of the step, with Python's exception class and the part of the message a caller reads:
    /// cooling while it is disabled, an unknown or NaN valve state while water moves, a NaN demand, and a
    /// requested ratio above 1, below 0 or NaN behind a buffer with water moving.
    #[test]
    fn the_step_refuses_where_python_refuses() {
        let parallel = handover_with("PARALLEL", true, false);
        for (name, overrides, message) in [
            ("cooling", vec![("State", -1.0)], "cooling is not enabled"),
            ("unknown valve", vec![("State", 0.5)], "unknown hds controller mode"),
            ("NaN valve", vec![("State", f64::NAN)], "unknown hds controller mode"),
            ("NaN demand", vec![("TheoreticalThermalBuildingDemand", f64::NAN)], "unacceptable value here nan"),
            ("ratio above one", vec![("RequestedPartLoadRatio", 1.2)], "a part-load ratio is a fraction from 0 to 1"),
            (
                "ratio below zero",
                vec![("RequestedPartLoadRatio", -1e-12)],
                "a part-load ratio is a fraction from 0 to 1",
            ),
            ("NaN ratio", vec![("RequestedPartLoadRatio", f64::NAN)], "a part-load ratio is a fraction from 0 to 1"),
        ] {
            let error = outputs_of(&parallel, &overrides).expect_err("a refusal");
            assert_eq!(error.class_name, "ValueError", "{name}");
            assert!(error.message.contains(message), "{name}: {error}");
        }
    }

    /// The requested ratio is read only behind a buffer and only while water moves; an unknown or NaN valve state,
    /// and even a NaN demand, are not refused while no water moves. All three are branch-order traps of
    /// `i_simulate`: the no-flow branch comes before the valve state and the demand are examined.
    #[test]
    fn no_water_or_no_buffer_leaves_the_ratio_and_the_valve_state_unchecked() {
        let series = handover_with("SERIES", false, true);
        let no_water = [("WaterMassFlowInput", 0.0), ("TheoreticalThermalBuildingDemand", f64::NAN)];
        for state_controller in [0.5, f64::NAN] {
            let overrides = [no_water.as_slice(), &[("State", state_controller)]].concat();
            let outputs = outputs_of(&series, &overrides).expect("no refusal while no water moves");
            assert_eq!(value_of(&series, &outputs, "WaterMassFlowHDS"), 0.0);
            assert_eq!(value_of(&series, &outputs, "ActualPartLoadRatio"), 0.0);
        }
        let outputs =
            outputs_of(&series, &[("RequestedPartLoadRatio", 1.2)]).expect("no ratio is read without a buffer");
        assert_eq!(value_of(&series, &outputs, "ActualPartLoadRatio"), 1.0);
        let parallel = handover_with("PARALLEL", true, true);
        let outputs = outputs_of(&parallel, &[("State", 0.0), ("RequestedPartLoadRatio", 1.2)])
            .expect("no ratio is read while the pump stands");
        assert_eq!(value_of(&parallel, &outputs, "ActualPartLoadRatio"), 0.0);
    }

    /// `-0.0` flow compares equal to zero and takes the free-convection branch; a subnormal positive flow is not
    /// zero and takes the heat-exchange branch, where an enormous `Q / (m c)` clamps the return at the room. A
    /// comparison that treated a tiny flow as zero, or rejected a negative zero, would take the wrong branch.
    #[test]
    fn a_negative_zero_flow_relaxes_while_a_subnormal_flow_exchanges_heat() {
        let handover = handover_with("SERIES", false, true);
        for (flow, exchanges) in [(-0.0, false), (f64::from_bits(1), true)] {
            let mut twin = HeatDistributionTwin::from_handover(&handover).expect("builds");
            let mut outputs = Outputs::new(handover.output_names.len());
            let inputs = inputs_with(&handover, &[("WaterMassFlowInput", flow)]);
            twin.simulate(Step { timestep: 0, force_convergence: false }, &inputs, &mut outputs).expect("a step");
            assert_same(value_of(&handover, &outputs, "WaterMassFlowHDS"), flow, "published flow");
            let ratio = if exchanges { 1.0 } else { 0.0 };
            assert_eq!(value_of(&handover, &outputs, "ActualPartLoadRatio"), ratio);
            if exchanges {
                assert_eq!(twin.state.current.water_output_temperature_in_celsius, 20.0, "return clamped at room");
                assert!(twin.state.current.thermal_power_delivered_in_watt > 0.0, "heat was exchanged");
            } else {
                assert_eq!(twin.state.current.thermal_power_delivered_in_watt, 0.0, "free convection");
            }
        }
    }

    /// Behind a buffer the circuit publishes this pass's values and scales both the flow and the delivered heat by
    /// the requested ratio; the state holds the same scaled power. At half load the heat is half of the full load's
    /// 20 900 W, and at full load it is that full-load value. Publishing the previous state, or scaling only one
    /// of flow and heat, would break the buffer's energy balance.
    #[test]
    fn behind_a_buffer_the_step_publishes_this_pass_and_runs_the_requested_ratio() {
        let handover = handover_with_design_flow(0.5);
        let mut twin = HeatDistributionTwin::from_handover(&handover).expect("builds");
        let step = Step { timestep: 0, force_convergence: false };
        // 0.5 kg/s of water (c_p 4180 J/(kg K)) cooled from 40 °C to 30 °C delivers 20 900 W at full load.
        let demand = 10.0 * HALF_KG_PER_SECOND_HEAT_CAPACITY_FLOW;
        for (ratio, flow, power) in [(0.5, 0.25, 10_450.0), (1.0, 0.5, 20_900.0)] {
            let mut outputs = Outputs::new(handover.output_names.len());
            let inputs = inputs_with(
                &handover,
                &[("TheoreticalThermalBuildingDemand", demand), ("RequestedPartLoadRatio", ratio)],
            );
            twin.simulate(step, &inputs, &mut outputs).expect("a step");
            assert_eq!(value_of(&handover, &outputs, "WaterTemperatureInlet"), 40.0);
            assert_eq!(value_of(&handover, &outputs, "WaterTemperatureOutput"), 30.0);
            assert_eq!(value_of(&handover, &outputs, "WaterTemperatureDifference"), 10.0);
            assert_eq!(value_of(&handover, &outputs, "ThermalPowerDelivered"), power);
            assert_eq!(value_of(&handover, &outputs, "HeatDeliveredInWatt"), power);
            assert_eq!(value_of(&handover, &outputs, "HeatDrawnForCoolingInWatt"), 0.0);
            assert_eq!(value_of(&handover, &outputs, "WaterMassFlowHDS"), flow);
            assert_eq!(value_of(&handover, &outputs, "ActualPartLoadRatio"), ratio);
            assert_eq!(twin.state.current.thermal_power_delivered_in_watt, power);
        }
    }

    /// Without a buffer the published temperatures and heat are the state as the pass found it, one step behind,
    /// while the mass flow is this pass's. A pass that published the state after writing it would lose the lag.
    #[test]
    fn without_a_buffer_the_values_lag_one_step_but_the_flow_does_not() {
        let handover = handover_with("SERIES", false, true);
        let mut twin = HeatDistributionTwin::from_handover(&handover).expect("builds");
        let step = Step { timestep: 0, force_convergence: false };
        let demand = 10.0 * HALF_KG_PER_SECOND_HEAT_CAPACITY_FLOW;
        let first_inputs =
            inputs_with(&handover, &[("TheoreticalThermalBuildingDemand", demand), ("WaterMassFlowInput", 0.5)]);
        let mut first = Outputs::new(handover.output_names.len());
        twin.simulate(step, &first_inputs, &mut first).expect("a step");
        // Python's `__init__` starts both state records at 21 °C and 0 W: the first step publishes that state.
        assert_eq!(value_of(&handover, &first, "WaterTemperatureInlet"), 21.0); // source: HeatDistribution.__init__
        assert_eq!(value_of(&handover, &first, "WaterTemperatureOutput"), 21.0); // source: HeatDistribution.__init__
        assert_eq!(value_of(&handover, &first, "WaterTemperatureDifference"), 0.0);
        assert_eq!(value_of(&handover, &first, "ThermalPowerDelivered"), 0.0); // source: HeatDistribution.__init__
        assert_eq!(value_of(&handover, &first, "WaterMassFlowHDS"), 0.5);
        assert_eq!(value_of(&handover, &first, "ActualPartLoadRatio"), 1.0);

        let second_inputs = inputs_with(
            &handover,
            &[
                ("TheoreticalThermalBuildingDemand", demand),
                ("WaterTemperatureInput", 45.0),
                ("WaterMassFlowInput", 0.8),
            ],
        );
        let mut second = Outputs::new(handover.output_names.len());
        twin.simulate(step, &second_inputs, &mut second).expect("a step");
        // The first pass's circuit: 40 °C in, 30 °C out, 20 900 W delivered. The published flow is this pass's 0.8.
        assert_eq!(value_of(&handover, &second, "WaterTemperatureInlet"), 40.0);
        assert_eq!(value_of(&handover, &second, "WaterTemperatureOutput"), 30.0);
        assert_eq!(value_of(&handover, &second, "WaterTemperatureDifference"), 10.0);
        assert_eq!(value_of(&handover, &second, "ThermalPowerDelivered"), demand);
        assert_eq!(value_of(&handover, &second, "HeatDeliveredInWatt"), demand);
        assert_eq!(value_of(&handover, &second, "WaterMassFlowHDS"), 0.8);
    }

    /// The snapshot uses Python's dotted paths and the float kind the dataclass declares; an int fits a float
    /// field, a str does not, an unrelated path is ignored, and restore brings back what save copied. A snapshot
    /// that dropped `previous_state`, or copied in the wrong direction, would break every iteration.
    #[test]
    fn the_memento_reads_saves_and_restores_the_state_paths() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let mut twin = HeatDistributionTwin::from_handover(&handover).expect("builds");
        let entries = twin.get_state();
        let names = [
            "state.water_output_temperature_in_celsius",
            "state.water_input_temperature_in_celsius",
            "state.thermal_power_delivered_in_watt",
            "previous_state.water_output_temperature_in_celsius",
            "previous_state.water_input_temperature_in_celsius",
            "previous_state.thermal_power_delivered_in_watt",
        ];
        assert_eq!(entries.len(), names.len());
        for (index, name) in names.iter().enumerate() {
            assert_eq!(&entries[index].0, name);
            assert!(matches!(entries[index].1, StateValue::Float(_)), "{name} is a float field");
        }
        assert_eq!(entries[0].1, StateValue::Float(21.0));
        assert_eq!(entries[2].1, StateValue::Float(0.0));
        twin.set_state("state.thermal_power_delivered_in_watt", &StateValue::Int(0))
            .expect("an int fits a float field");
        let error = twin
            .set_state("state.water_input_temperature_in_celsius", &StateValue::Str("warm".into()))
            .expect_err("a str does not fit a float field");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("should be Float"), "{error}");
        assert!(twin.set_state("pump.design_mass_flow_in_kg_per_second", &StateValue::Float(0.2)).is_ok());
        twin.save_state();
        twin.state.current.water_input_temperature_in_celsius = 40.0;
        twin.restore_state();
        assert_eq!(twin.state.current.water_input_temperature_in_celsius, 21.0);
        assert_eq!(twin.state.current.thermal_power_delivered_in_watt, 0.0);
    }

    /// One configuration's values as the test writes them into the hand-over, and what `__init__` and `build`
    /// must derive from them.
    struct DerivedCase {
        /// The configured position of the buffer.
        position: PositionHotWaterStorageInSystemSetup,
        /// `heating_distribution_system_water_mass_flow_rate_in_kg_per_second`, in kg/s.
        flow: f64,
        /// `absolute_conditioned_floor_area_in_m2`, in m².
        area: f64,
        /// `cooling_enabled`.
        cooling: bool,
        /// `pumps_its_design_flow`.
        pumps: bool,
        /// `pump.design_mass_flow_in_kg_per_second`, or `None` where Python creates no pump.
        pump_flow: Option<f64>,
        /// `declares_energy_ports`.
        declares: bool,
        /// `my_simulation_parameters.seconds_per_timestep`, in s.
        seconds: i64,
    }

    /// Assert that the construction and the built twin hold the configuration's own values, the run's step length,
    /// water's two constants and the initial state of Python's `__init__`. A value derived from the hand-over's
    /// top-level step length instead of `simulation_parameters`, or a pump created in a position that reads its
    /// generator's flow, would fail here.
    fn assert_derived(value: &Value, expected: &DerivedCase) {
        assert_eq!(value["seconds_per_timestep"], json!(900), "the top-level step length stays 900 s");
        let construction = construction_of(value);
        let twin = HeatDistributionTwin::from_handover(&parse(value)).expect("builds");
        assert_eq!(construction.design_mass_flow_in_kg_per_second, expected.flow);
        assert_eq!(construction.cooling_enabled, expected.cooling);
        assert_eq!(construction.position, expected.position);
        assert_eq!(construction.pumps_its_design_flow, expected.pumps);
        assert_eq!(construction.pump_design_mass_flow_in_kg_per_second, expected.pump_flow);
        assert_eq!(construction.declares_energy_ports, expected.declares);
        assert_eq!(construction.properties.absolute_conditioned_floor_area_in_m2, expected.area);
        assert_eq!(construction.properties.specific_heat_capacity_of_water_in_joule_per_kilogram_per_celsius, WATER_C);
        assert_eq!(construction.properties.density_of_water_in_kg_per_m3, WATER_RHO);
        assert_eq!(construction.properties.seconds_per_timestep, expected.seconds);
        assert_eq!(construction.state.current, state(21.0, 21.0, 0.0));
        assert_eq!(construction.state.saved, state(21.0, 21.0, 0.0));
        assert_eq!(twin.properties, construction.properties);
        assert_eq!(twin.position, construction.position);
        assert_eq!(twin.cooling_enabled, construction.cooling_enabled);
        assert_eq!(twin.pump_design_mass_flow_in_kg_per_second, construction.pump_design_mass_flow_in_kg_per_second);
        assert_eq!(twin.state, construction.state);
        let handover = parse(value);
        let config = HeatDistributionConfig::from_fields(&handover.config).expect("a resolved configuration");
        assert_eq!(config.heating_system, HeatDistributionSystemType::Floorheating);
        assert_eq!(handover.component_name, "HeatDistributionSystem");
    }

    /// The constructor reads three configurations: the example's 900 s buffer, a 60 s circuit that reads its
    /// generator's flow, and a 3600 s circuit that pumps its own fixed flow. Only `simulation_parameters`'s
    /// step length changes, so the derived step length must follow it and not the hand-over's top-level 900 s.
    #[test]
    fn the_constructor_reads_the_configuration_and_the_runs_parameters() {
        assert_derived(
            &example_json(),
            &DerivedCase {
                position: PositionHotWaterStorageInSystemSetup::Parallel,
                flow: 0.27,
                area: 121.2,
                cooling: false,
                pumps: true,
                pump_flow: Some(0.27),
                declares: true,
                seconds: 900,
            },
        );
        let mut series = example_json();
        series["config"]["position_hot_water_storage_in_system"] = json!("SERIES");
        series["config"]["pumps_the_distribution_loop"] = json!(false);
        series["config"]["water_mass_flow_rate_in_kg_per_second"] = json!(0.8);
        series["config"]["absolute_conditioned_floor_area_in_m2"] = json!(400.0);
        series["config"]["cooling_enabled"] = json!(true);
        series["simulation_parameters"]["seconds_per_timestep"] = json!(60);
        assert_derived(
            &series,
            &DerivedCase {
                position: PositionHotWaterStorageInSystemSetup::Series,
                flow: 0.8,
                area: 400.0,
                cooling: true,
                pumps: false,
                pump_flow: None,
                declares: false,
                seconds: 60,
            },
        );
        let mut fixed = example_json();
        fixed["config"]["position_hot_water_storage_in_system"] = json!("NO_STORAGE_MASS_FLOW_FIX");
        fixed["config"]["water_mass_flow_rate_in_kg_per_second"] = json!(0.21);
        fixed["config"]["absolute_conditioned_floor_area_in_m2"] = json!(92.5);
        fixed["config"]["cooling_enabled"] = json!(true);
        fixed["simulation_parameters"]["seconds_per_timestep"] = json!(3600);
        assert_derived(
            &fixed,
            &DerivedCase {
                position: PositionHotWaterStorageInSystemSetup::NoStorageMassFlowFix,
                flow: 0.21,
                area: 92.5,
                cooling: true,
                pumps: true,
                pump_flow: Some(0.21),
                declares: false,
                seconds: 3600,
            },
        );
    }

    /// `refuse_a_pumping_flag_the_position_contradicts`: all four positions refuse a flag that disagrees with the
    /// flow behaviour `__init__` derives from the position, with Python's class and the flag to set.
    #[test]
    fn every_position_refuses_a_pumping_flag_it_contradicts() {
        for (position, pumps) in [
            ("PARALLEL", true),
            ("NO_STORAGE_MASS_FLOW_FIX", true),
            ("SERIES", false),
            ("NO_STORAGE_MASS_FLOW_FROM_HEAT_GENERATOR", false),
        ] {
            let mut value = example_json();
            value["config"]["position_hot_water_storage_in_system"] = json!(position);
            value["config"]["pumps_the_distribution_loop"] = json!(!pumps);
            let error = refusal_of(&value);
            assert_eq!(error.class_name, "ValueError", "{position}");
            assert!(error.message.contains("pumps_the_distribution_loop"), "{error}");
            assert!(error.message.contains(position), "{error}");
            assert!(error.message.contains("set pumps_the_distribution_loop:"), "{error}");
        }
    }

    /// `refuse_a_design_flow_that_moves_no_water`: a pumping circuit's design flow must be above 0 kg/s; a circuit
    /// that reads its generator's flow does not use the design flow and Python accepts zero there. A NaN passes
    /// Python's `<= 0` check, because a NaN fails every comparison.
    #[test]
    fn a_pumping_design_flow_that_moves_no_water_is_refused() {
        for position in ["PARALLEL", "NO_STORAGE_MASS_FLOW_FIX"] {
            for flow in [0.0, -0.0, -0.2] {
                let mut value = example_json();
                value["config"]["position_hot_water_storage_in_system"] = json!(position);
                value["config"]["water_mass_flow_rate_in_kg_per_second"] = json!(flow);
                let error = refusal_of(&value);
                assert_eq!(error.class_name, "ValueError", "{position} at {flow}");
                assert!(error.message.contains("water_mass_flow_rate_in_kg_per_second"), "{error}");
                assert!(error.message.contains("must be above 0 kg/s"), "{error}");
            }
        }
        let mut generator_flow = example_json();
        generator_flow["config"]["position_hot_water_storage_in_system"] = json!("SERIES");
        generator_flow["config"]["pumps_the_distribution_loop"] = json!(false);
        generator_flow["config"]["water_mass_flow_rate_in_kg_per_second"] = json!(0.0);
        let twin = HeatDistributionTwin::from_handover(&parse(&generator_flow)).expect("Python accepts this flow");
        assert_eq!(twin.pump_design_mass_flow_in_kg_per_second, None);

        let mut nan_flow = example_json();
        nan_flow["config"]["water_mass_flow_rate_in_kg_per_second"] = json!(null);
        let twin = HeatDistributionTwin::from_handover(&parse(&nan_flow)).expect("a NaN fails the <= 0 comparison");
        assert!(twin.pump_design_mass_flow_in_kg_per_second.expect("a design flow").is_nan());
    }

    /// A component's refusals name the runtime name the hand-over carries, not a name decoded from its identity.
    /// A caller that read the configuration's `component_id` would report the wrong component.
    #[test]
    fn the_component_name_comes_from_the_handover() {
        let mut renamed = example_json();
        renamed["component_name"] = json!("BuildingA_HeatDistributionSystem");
        renamed["config"]["component_id"] = json!({"name": "IgnoredConfigurationName"});
        renamed["config"]["pumps_the_distribution_loop"] = json!(false);
        let error = refusal_of(&renamed);
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.starts_with("BuildingA_HeatDistributionSystem:"), "{error}");
    }

    /// A whole component needs the run's parameters; a hand-over written for a twin of the step carries none.
    /// A default step length in their place would quietly integrate free convection over the wrong time.
    #[test]
    fn a_handover_without_simulation_parameters_is_refused() {
        let mut value = example_json();
        value.as_object_mut().expect("a hand-over object").remove("simulation_parameters");
        let refusal = refusal_of(&value);
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("simulation_parameters"), "{refusal}");
    }
}
