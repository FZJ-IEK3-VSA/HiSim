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

use hisim_component::numbers::{py_float_repr, py_max, py_min};
use hisim_component::{
    Component, Fields, Handover, Memento, Outputs, Refusal, SimulationParameters, StateRecord, StateValue, Step,
    WireEnum, WireEnumMember,
};

use crate::configuration::{LoadTypes, PhysicsConfig};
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

/// `PositionHotWaterStorageInSystemSetup`: where the space-heating buffer stands, by the member's name.
///
/// Only `PARALLEL` changes what the step publishes and whether it reads a requested part-load ratio; `__init__` also
/// derives `pumps_its_design_flow` from the position, as `POSITIONS_PUMPING_THE_DESIGN_FLOW` states.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PositionHotWaterStorageInSystemSetup {
    /// Behind a buffer: the circuit pumps its design flow and publishes this pass's values.
    Parallel,
    /// The buffer is in series with the generator: the circuit runs on the generator's flow.
    Series,
    /// No buffer: the circuit runs on the flow its heat generator pumps.
    NoStorageMassFlowFromHeatGenerator,
    /// No buffer: the circuit pumps its own design flow.
    NoStorageMassFlowFix,
}

impl WireEnum for PositionHotWaterStorageInSystemSetup {
    const PYTHON_NAME: &'static str = "PositionHotWaterStorageInSystemSetup";
    const MEMBERS: &'static [Self] =
        &[Self::Parallel, Self::Series, Self::NoStorageMassFlowFromHeatGenerator, Self::NoStorageMassFlowFix];

    fn wire_member(self) -> WireEnumMember<Self> {
        match self {
            Self::Parallel => WireEnumMember::new("PARALLEL", "PARALLEL", &["PARALLEL"], self),
            Self::Series => WireEnumMember::new("SERIES", "SERIES", &["SERIES"], self),
            Self::NoStorageMassFlowFromHeatGenerator => WireEnumMember::new(
                "NO_STORAGE_MASS_FLOW_FROM_HEAT_GENERATOR",
                "NO_STORAGE_MASS_FLOW_FROM_HEAT_GENERATOR",
                &["NO_STORAGE_MASS_FLOW_FROM_HEAT_GENERATOR"],
                self,
            ),
            Self::NoStorageMassFlowFix => WireEnumMember::new(
                "NO_STORAGE_MASS_FLOW_FIX",
                "NO_STORAGE_MASS_FLOW_FIX",
                &["NO_STORAGE_MASS_FLOW_FIX"],
                self,
            ),
        }
    }
}

impl PositionHotWaterStorageInSystemSetup {
    /// `PositionHotWaterStorageInSystemSetup.value`: the member's name, as Python's refusals spell it.
    pub fn name(self) -> &'static str {
        self.python_value()
    }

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
    pub fn from_config(config: &HeatDistributionConfig, parameters: &SimulationParameters) -> Self {
        let water = PhysicsConfig::get_properties_for_energy_carrier(LoadTypes::Water);
        Self {
            absolute_conditioned_floor_area_in_m2: config.absolute_conditioned_floor_area_in_m2,
            specific_heat_capacity_of_water_in_joule_per_kilogram_per_celsius: water
                .specific_heat_capacity_in_joule_per_kg_per_kelvin,
            density_of_water_in_kg_per_m3: water.density_in_kg_per_m3,
            seconds_per_timestep: parameters.seconds_per_timestep,
        }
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
            properties: HeatDistributionProperties::from_config(config, parameters),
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

    /// A recorded whole-component hand-over of this component: a January week at 900 s, behind a buffer.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// One recorded free-convection case: its step length, floor area, previous state, room and three expected values.
    struct FreeConvectionCase {
        seconds_per_timestep: i64,
        area_in_m2: f64,
        previous: HeatDistributionSystemState,
        residence_in_celsius: f64,
        expected_input_in_celsius: f64,
        expected_output_in_celsius: f64,
        expected_power_in_watt: f64,
    }

    /// The step constants of one circuit, as `HeatDistribution.build` derives them from `PhysicsConfig`.
    fn properties(seconds_per_timestep: i64, absolute_conditioned_floor_area_in_m2: f64) -> HeatDistributionProperties {
        let water = PhysicsConfig::get_properties_for_energy_carrier(LoadTypes::Water);
        HeatDistributionProperties {
            absolute_conditioned_floor_area_in_m2,
            specific_heat_capacity_of_water_in_joule_per_kilogram_per_celsius: water
                .specific_heat_capacity_in_joule_per_kg_per_kelvin,
            density_of_water_in_kg_per_m3: water.density_in_kg_per_m3,
            seconds_per_timestep,
        }
    }

    /// The recorded hand-over as a JSON value, for a test to change its configuration or parameters.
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

    /// Two floats agree bit for bit, or both are NaN, as the harness compares them.
    fn assert_same(got: f64, expected: f64, what: &str) {
        if expected.is_nan() || got.is_nan() {
            assert!(got.is_nan() && expected.is_nan(), "{what}: {got:?} against {expected:?}");
        } else {
            assert_eq!(got.to_bits(), expected.to_bits(), "{what}: {got:?} against {expected:?}");
        }
    }

    /// The free-convection values agree within the gate's tolerance: numpy's `exp` can differ from Rust's in the
    /// last bit.
    fn assert_close(got: f64, expected: f64, what: &str) {
        if expected.is_nan() || got.is_nan() {
            assert!(got.is_nan() && expected.is_nan(), "{what}: {got:?} against {expected:?}");
        } else if expected.is_infinite() {
            assert_eq!(got, expected, "{what}: {got:?} against {expected:?}");
        } else {
            assert!((got - expected).abs() <= 1e-9 * expected.abs().max(1.0), "{what}: {got:?} against {expected:?}");
        }
    }

    /// A hand-over like the recorded one, with the configuration's position, pumping flag and cooling decision
    /// changed. The flag must agree with the position, as Python's first configuration check requires.
    fn handover_with(position: &str, pumps_the_distribution_loop: bool, cooling_enabled: bool) -> Handover {
        let mut json = example_json();
        json["config"]["position_hot_water_storage_in_system"] = json!(position);
        json["config"]["pumps_the_distribution_loop"] = json!(pumps_the_distribution_loop);
        json["config"]["cooling_enabled"] = json!(cooling_enabled);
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

    /// Every branch of the heat exchange: heating with and without the clamp, cooling with and without the clamp,
    /// either supply on the wrong side of the room, a demand of zero of either sign, and non-finite inputs. The
    /// expected values were recorded from Python's method, bit for bit.
    #[test]
    fn heat_exchange_follows_every_branch() {
        let cases: &[(f64, f64, f64, f64, f64, f64)] = &[
            (3000.0, 40.0, 20.0, 0.35, 37.94941900205058, 2999.9999999999977),
            (1e6, 25.0, 20.0, 0.35, 20.0, 7315.0),
            (3000.0, 20.0, 20.0, 0.35, 20.0, 0.0),
            (3000.0, 16.0, 20.0, 0.35, 16.0, 0.0),
            (-2000.0, 12.0, 20.0, 0.35, 13.367053998632946, -1999.9999999999993),
            (-1e6, 12.0, 20.0, 0.35, 20.0, -11704.0),
            (-2000.0, 20.0, 20.0, 0.35, 20.0, 0.0),
            (0.0, 40.0, 20.0, 0.35, 40.0, 0.0),
            (-0.0, 40.0, 20.0, 0.35, 40.0, 0.0),
            (f64::INFINITY, 40.0, 20.0, 0.35, 20.0, 29260.0),
            (f64::NEG_INFINITY, 12.0, 20.0, 0.35, 20.0, -11704.0),
            (1.7e308, f64::INFINITY, 20.0, 0.35, f64::INFINITY, f64::NAN),
            (f64::from_bits(1), 40.0, 20.0, f64::from_bits(1), 39.99976076555024, f64::from_bits(1)),
        ];
        let properties = properties(900, 150.0);
        for (demand, input, residence, flow, expected_output, expected_power) in cases {
            let result =
                determine_water_temperature_output_after_heat_exchange_with_building_and_effective_thermal_power(
                    &HeatExchangeRequest {
                        water_mass_flow_in_kg_per_second: *flow,
                        water_temperature_input_in_celsius: *input,
                        theoretical_thermal_buiding_demand_in_watt: *demand,
                        residence_temperature_in_celsius: *residence,
                    },
                    &properties,
                )
                .expect("a demand Python accepts");
            assert_same(result.water_temperature_output_in_celsius, *expected_output, "return temperature");
            assert_same(result.thermal_power_delivered_effective_in_watt, *expected_power, "delivered power");
        }
    }

    /// A NaN demand is none of `> 0`, `< 0` and `== 0`; the last `else` of the Python method refuses it.
    #[test]
    fn heat_exchange_refuses_a_nan_demand() {
        let error = determine_water_temperature_output_after_heat_exchange_with_building_and_effective_thermal_power(
            &HeatExchangeRequest {
                water_mass_flow_in_kg_per_second: 0.35,
                water_temperature_input_in_celsius: 40.0,
                theoretical_thermal_buiding_demand_in_watt: f64::NAN,
                residence_temperature_in_celsius: 20.0,
            },
            &properties(900, 150.0),
        )
        .expect_err("a NaN demand");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("unacceptable value here nan"), "{error}");
    }

    /// Python's float division by zero raises where Rust's would give an infinity; both heat-exchange functions
    /// must refuse with Python's exception class rather than publish a non-finite temperature.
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
    }

    /// Free convection decays all three state values from the room with one time constant; the operand order of the
    /// pipe volume, the surface and `exp(-dt / tau)` decides the last bits. Expected values recorded from Python.
    #[test]
    fn free_convection_relaxes_the_inlet_return_and_power_from_the_state() {
        let cases = &[
            FreeConvectionCase {
                seconds_per_timestep: 900,
                area_in_m2: 150.0,
                previous: state(30.0, 35.0, 2500.0),
                residence_in_celsius: 20.0,
                expected_input_in_celsius: 31.070938348913042,
                expected_output_in_celsius: 27.38062556594203,
                expected_power_in_watt: 1845.1563914855071,
            },
            FreeConvectionCase {
                seconds_per_timestep: 60,
                area_in_m2: 40.0,
                previous: state(21.0, 21.0, 0.0),
                residence_in_celsius: 20.0,
                expected_input_in_celsius: 20.979955176924097,
                expected_output_in_celsius: 20.979955176924097,
                expected_power_in_watt: 0.0,
            },
            FreeConvectionCase {
                seconds_per_timestep: 3600,
                area_in_m2: 400.0,
                previous: state(-5.0, 80.0, -10000.0),
                residence_in_celsius: 22.0,
                expected_input_in_celsius: 39.210785285400206,
                expected_output_in_celsius: 13.988082711968868,
                expected_power_in_watt: -2967.3767733448635,
            },
        ];
        for case in cases {
            let result = determine_water_temperature_input_output_effective_thermal_power_without_mass_flow(
                &NoMassFlowRequest { residence_temperature_in_celsius: case.residence_in_celsius },
                &properties(case.seconds_per_timestep, case.area_in_m2),
                &case.previous,
            )
            .expect("a finite time constant");
            assert_close(result.water_temperature_input_in_celsius, case.expected_input_in_celsius, "relaxed inlet");
            assert_close(result.water_temperature_output_in_celsius, case.expected_output_in_celsius, "relaxed return");
            assert_close(result.thermal_power_delivered_in_watt, case.expected_power_in_watt, "decayed power");
        }
    }

    /// Non-finite state values and room temperatures pass through the decay unchanged, as Python carries them.
    #[test]
    fn free_convection_carries_non_finite_values_as_python_does() {
        let result = determine_water_temperature_input_output_effective_thermal_power_without_mass_flow(
            &NoMassFlowRequest { residence_temperature_in_celsius: f64::INFINITY },
            &properties(900, 150.0),
            &state(f64::NEG_INFINITY, f64::INFINITY, f64::NAN),
        )
        .expect("no refusal for non-finite values");
        assert!(result.water_temperature_input_in_celsius.is_nan(), "inf + (inf - inf) * decay");
        assert!(result.water_temperature_output_in_celsius.is_nan(), "inf + (-inf - inf) * decay");
        assert!(result.thermal_power_delivered_in_watt.is_nan());
    }

    /// A pump stops exactly at a zero valve state, of either sign, and not at a NaN.
    #[test]
    fn the_pump_stops_only_at_a_zero_valve_state() {
        assert!(pump_stopped_by_the_valve(0.0));
        assert!(pump_stopped_by_the_valve(-0.0));
        assert!(!pump_stopped_by_the_valve(1.0));
        assert!(!pump_stopped_by_the_valve(-1.0));
        assert!(!pump_stopped_by_the_valve(f64::NAN));
    }

    /// Every refusal of the step: cooling while it is disabled, an unknown or NaN valve state while water moves, a
    /// NaN demand, and a requested ratio above 1, below 0 or NaN behind a buffer with water moving.
    #[test]
    fn the_step_refuses_where_python_refuses() {
        let parallel = handover_with("PARALLEL", true, false);
        for (name, overrides) in [
            ("cooling", vec![("State", -1.0)]),
            ("unknown valve", vec![("State", 0.5)]),
            ("NaN valve", vec![("State", f64::NAN)]),
            ("NaN demand", vec![("TheoreticalThermalBuildingDemand", f64::NAN)]),
            ("ratio above one", vec![("RequestedPartLoadRatio", 1.2)]),
            ("ratio below zero", vec![("RequestedPartLoadRatio", -1e-12)]),
            ("NaN ratio", vec![("RequestedPartLoadRatio", f64::NAN)]),
        ] {
            let error = outputs_of(&parallel, &overrides).expect_err("a refusal");
            assert_eq!(error.class_name, "ValueError", "{name}");
        }
    }

    /// The requested ratio is read only behind a buffer and only while water moves; an unknown or NaN valve state is
    /// not refused while no water moves. Both omissions are branch-order traps of `i_simulate`.
    #[test]
    fn no_water_or_no_buffer_leaves_the_ratio_and_the_valve_state_unchecked() {
        let series = handover_with("SERIES", false, true);
        let no_water = &[("WaterMassFlowInput", 0.0)];
        for state_controller in [0.5, f64::NAN] {
            let outputs = outputs_of(&series, &[no_water.as_slice(), &[("State", state_controller)]].concat())
                .expect("no refusal while no water moves");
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

    /// Behind a buffer the circuit publishes this pass's values and scales both the flow and the delivered heat by
    /// the requested ratio; the state holds the same scaled power.
    #[test]
    fn behind_a_buffer_the_step_publishes_this_pass_and_runs_the_requested_ratio() {
        let handover = handover_with("PARALLEL", true, false);
        let mut twin = HeatDistributionTwin::from_handover(&handover).expect("builds");
        let mut outputs = Outputs::new(handover.output_names.len());
        let inputs = inputs_with(&handover, &[("RequestedPartLoadRatio", 0.5)]);
        twin.simulate(Step { timestep: 0, force_convergence: false }, &inputs, &mut outputs).expect("a step");
        assert_eq!(value_of(&handover, &outputs, "WaterTemperatureInlet"), 40.0);
        assert_same(value_of(&handover, &outputs, "WaterTemperatureOutput"), 38.22789296473507, "return");
        assert_same(value_of(&handover, &outputs, "ThermalPowerDelivered"), 1000.0000000000005, "scaled power");
        assert_eq!(value_of(&handover, &outputs, "WaterMassFlowHDS"), 0.135);
        assert_eq!(value_of(&handover, &outputs, "ActualPartLoadRatio"), 0.5);
        assert_same(twin.state.current.thermal_power_delivered_in_watt, 1000.0000000000005, "state power");
    }

    /// Without a buffer the published temperatures and heat are the state as the pass found it, while the mass flow
    /// is this pass's. A pass that published the state after writing it would lose the one-step lag.
    #[test]
    fn without_a_buffer_the_values_lag_one_step_but_the_flow_does_not() {
        let handover = handover_with("SERIES", false, true);
        let mut twin = HeatDistributionTwin::from_handover(&handover).expect("builds");
        let step = Step { timestep: 0, force_convergence: false };
        let mut first = Outputs::new(handover.output_names.len());
        twin.simulate(step, &inputs_with(&handover, &[]), &mut first).expect("a step");
        assert_eq!(value_of(&handover, &first, "WaterTemperatureInlet"), 21.0);
        assert_eq!(value_of(&handover, &first, "WaterTemperatureOutput"), 21.0);
        assert_eq!(value_of(&handover, &first, "ThermalPowerDelivered"), 0.0);
        assert_eq!(value_of(&handover, &first, "WaterMassFlowHDS"), 0.3);

        let mut second = Outputs::new(handover.output_names.len());
        twin.simulate(
            step,
            &inputs_with(&handover, &[("WaterTemperatureInput", 45.0), ("WaterMassFlowInput", 0.5)]),
            &mut second,
        )
        .expect("a step");
        assert_eq!(value_of(&handover, &second, "WaterTemperatureInlet"), 40.0);
        assert_same(value_of(&handover, &second, "WaterTemperatureOutput"), 38.40510366826156, "lagged return");
        assert_eq!(value_of(&handover, &second, "WaterMassFlowHDS"), 0.5);
    }

    /// The constructor initializes the state record; its snapshot uses Python's dotted paths and the float kind the
    /// Python dataclass declares. An int in a float field is fine, and restoring after a pass brings back the values
    /// save copied at the start of the timestep.
    #[test]
    fn the_memento_reads_saves_and_restores_the_state_paths() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let mut twin = HeatDistributionTwin::from_handover(&handover).expect("builds");
        let entries = twin.get_state();
        assert_eq!(entries.len(), 6);
        assert_eq!(entries[0].0, "state.water_output_temperature_in_celsius");
        assert_eq!(entries[1].0, "state.water_input_temperature_in_celsius");
        assert_eq!(entries[2].0, "state.thermal_power_delivered_in_watt");
        assert_eq!(entries[3].0, "previous_state.water_output_temperature_in_celsius");
        assert_eq!(entries[2].1, StateValue::Float(0.0));
        twin.set_state("state.thermal_power_delivered_in_watt", &StateValue::Int(0))
            .expect("an int fits a float field");
        assert!(twin.set_state("pump.design_mass_flow_in_kg_per_second", &StateValue::Float(0.2)).is_ok());
        twin.save_state();
        twin.state.current.water_input_temperature_in_celsius = 40.0;
        twin.restore_state();
        assert_eq!(twin.state.current.water_input_temperature_in_celsius, 21.0);
        assert_eq!(twin.state.current.thermal_power_delivered_in_watt, 0.0);
    }

    /// One configuration's values as Python's `HeatDistribution.__init__`, `build()` and `i_prepare_simulation`
    /// leave them, to assert against the Rust construction and the built twin.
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

    /// Assert the values Python computed for one configuration, both in the construction and in the built twin.
    fn assert_derived(value: &Value, expected: &DerivedCase) {
        let construction = construction_of(value);
        let twin = HeatDistributionTwin::from_handover(&parse(value)).expect("builds");
        assert_eq!(construction.design_mass_flow_in_kg_per_second, expected.flow);
        assert_eq!(construction.cooling_enabled, expected.cooling);
        assert_eq!(construction.position, expected.position);
        assert_eq!(construction.pumps_its_design_flow, expected.pumps);
        assert_eq!(construction.pump_design_mass_flow_in_kg_per_second, expected.pump_flow);
        assert_eq!(construction.declares_energy_ports, expected.declares);
        assert_eq!(construction.properties.absolute_conditioned_floor_area_in_m2, expected.area);
        // Python's `PhysicsConfig.get_properties_for_energy_carrier(LoadTypes.WATER)` and `SimulationParameters`.
        assert_eq!(construction.properties.specific_heat_capacity_of_water_in_joule_per_kilogram_per_celsius, 4180.0);
        assert_eq!(construction.properties.density_of_water_in_kg_per_m3, 992.0);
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

    /// The derived values of three configurations, recorded from Python with
    /// `hisim.rust_engine.standin.component_from_handover`: the example's 900 s buffer, a 60 s circuit that reads its
    /// generator's flow, and a 3600 s circuit that pumps its own fixed flow. `simulation_parameters`, not the
    /// hand-over's top-level step length, decides the step length the free-convection branch integrates over.
    #[test]
    fn the_constructor_derives_python_values_of_three_configurations() {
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
    /// flow behaviour `__init__` derives from the position.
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
        }
    }

    /// `refuse_a_design_flow_that_moves_no_water`: a pumping circuit's design flow must be above 0 kg/s; a circuit
    /// that reads its generator's flow does not use the design flow and Python accepts zero there.
    #[test]
    fn a_pumping_design_flow_that_moves_no_water_is_refused() {
        for position in ["PARALLEL", "NO_STORAGE_MASS_FLOW_FIX"] {
            for flow in [0.0, -0.0, -0.2] {
                let mut value = example_json();
                value["config"]["position_hot_water_storage_in_system"] = json!(position);
                value["config"]["water_mass_flow_rate_in_kg_per_second"] = json!(flow);
                let error = refusal_of(&value);
                assert_eq!(error.class_name, "ValueError", "{position} at {flow}");
                assert!(error.message.contains("must be above 0 kg/s"), "{error}");
            }
        }
        let mut generator_flow = example_json();
        generator_flow["config"]["position_hot_water_storage_in_system"] = json!("SERIES");
        generator_flow["config"]["pumps_the_distribution_loop"] = json!(false);
        generator_flow["config"]["water_mass_flow_rate_in_kg_per_second"] = json!(0.0);
        let twin = HeatDistributionTwin::from_handover(&parse(&generator_flow)).expect("Python accepts this flow");
        assert_eq!(twin.pump_design_mass_flow_in_kg_per_second, None);
    }

    /// A component's refusals name the runtime name the hand-over carries, not a name decoded from its identity.
    #[test]
    fn the_component_name_comes_from_the_handover() {
        let mut renamed = example_json();
        renamed["component_name"] = json!("BuildingA_HeatDistributionSystem");
        renamed["config"]["component_id"] = json!({"name": "IgnoredConfigurationName"});
        renamed["config"]["pumps_the_distribution_loop"] = json!(false);
        let error = refusal_of(&renamed);
        assert!(error.message.starts_with("BuildingA_HeatDistributionSystem:"), "{error}");
    }

    /// A whole component needs the run's parameters; a hand-over written for a twin of the step carries none.
    #[test]
    fn a_handover_without_simulation_parameters_is_refused() {
        let mut value = example_json();
        value.as_object_mut().expect("a hand-over object").remove("simulation_parameters");
        let refusal = refusal_of(&value);
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("simulation_parameters"), "{refusal}");
    }
}
