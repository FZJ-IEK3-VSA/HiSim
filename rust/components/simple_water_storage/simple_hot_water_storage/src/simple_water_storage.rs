//! HiSim's space-heating buffer `SimpleHotWaterStorage` as a whole Rust component, mirroring
//! `hisim/components/simple_water_storage.py`: the component's `SimpleHotWaterStorageConfig`-reading `__init__`,
//! `build()`, `i_prepare_simulation`, `i_simulate`, `i_save_state` and `i_restore_state`, the surroundings and
//! calculation helpers of its base class `SimpleWaterStorage`, the state dataclass and the `StartOfStepNodeStep` result.
//!
//! Built from the component's interface alone — the realized configuration, the run's simulation parameters and its
//! ports as wired — the constructor derives what Python derives when it is built: the water mass, the cylinder's
//! surface, the loss coefficient, the heat capacity, the mixing factors, the step length, the model switch and the
//! initial state. It refuses what Python refuses, with the Python exception's class. The configuration's generic
//! decoding, validation and sizing belong to Python's reader and are not repeated here.
//!
//! The step chooses one of three models once, when the component is built: the iterated mixed node
//! (`hisim.hydronics.MixedNode.step`), the start-of-step node (`start_of_step_node_step`), both of them followed by
//! `publish_node_step`, or the older mass-mixing law (`simulate_stratification_path`). `hisim/hydronics.py` is the
//! shared crate `hisim-hydronics`, which this module calls for `mixed_node_step`, `circuit_power_w`, `check_constants`
//! and the water constants; `hisim/components/configuration.py`'s water properties are the same
//! `Water.SPECIFIC_HEAT_J_PER_KG_K`.
//!
//! Every expression keeps Python's order of operations, in the constructor as in the step: floating point is not
//! associative, and a different derivation of a constant shows in every output of the run.

use hisim_component::loadtypes::InstallationLocation;
use hisim_component::numbers::{fsum, py_float_repr, py_round};
use hisim_component::state::StateField;
use hisim_component::{
    Component, Declaration, Fields, Handover, InputPort, Memento, Outputs, Refusal, SimulationParameters, StateRecord,
    StateValue, Step,
};
use hisim_config::laws::{as_f64, ConfigSizingError};
use hisim_config::{OwnFieldsView, RunPaths, SizingContext};
use hisim_hydronics::engine as hydronics;
use hisim_postprocessing::{CapexCostDataClass, ComponentKpis, ComponentRun, KpiEntry, OpexCostDataClass};
use serde_json::Value;

use crate::ports::{EndOfStepWithoutCircuitOutputs, GeneratorInputs, StorageInputs, StorageOutputs};
use crate::NUMBER_OF_CIRCUITS;

/// `start_of_step_node_step`'s default `heat_drawn_w`, in W: this buffer draws heat through circuits only.
pub const HEAT_DRAWN_IN_WATT: f64 = 0.0;

/// The state value outside the state dataclass that `publish_node_step` and `i_doublecheck` read, by its snapshot path.
pub const MEAN_WATER_TEMPERATURE_PATH: &str = "mean_water_temperature_in_water_storage_in_celsius";

/// `SimpleHotWaterStorage.INITIAL_TEMPERATURE_IN_CELSIUS`: the buffer's temperature before its first step, in °C.
pub const INITIAL_TEMPERATURE_IN_CELSIUS: f64 = 35.0;

/// `SimpleHotWaterStorage.LONGEST_MIXED_NODE_STEP_IN_SECONDS`: the longest step a mixed node may iterate over, in s.
pub const LONGEST_MIXED_NODE_STEP_IN_SECONDS: f64 = 600.0;

/// `SimulationParameters.PART_LOAD_ABOVE_SECONDS_DEFAULT`, in s: the threshold the safety refusal recommends.
const PART_LOAD_ABOVE_SECONDS_DEFAULT: f64 = 600.0;

/// `SimpleWaterStorage.calculate_mixing_factor_for_water_temperature_outputs`: the hour its factors divide by, in s.
const SECONDS_PER_HOUR: f64 = 3600.0;

/// `SimpleWaterStorage.calculate_surface_area_of_storage`: litres to cubic metres.
const CUBIC_METERS_PER_LITER: f64 = 1e-3;

/// `SimpleWaterStorage.calculate_surface_area_of_storage`: the cylinder's height, in radii.
const HEIGHT_IN_RADII: f64 = 4.0;

/// `SimpleWaterStorage.calculate_surface_area_of_storage`: Python's `1 / 3` in `V = 4 pi r³`.
const CUBE_ROOT_EXPONENT: f64 = 1.0 / 3.0;

/// `np.pi`, a plain Python float in the surface's arithmetic.
const PI: f64 = std::f64::consts::PI;

hisim_component::state_record! {
    /// `SimpleWaterStorageState`: the buffer's temperature, its loss of temperature and its standby loss between steps.
    ///
    /// Python initialises `temperature_loss_in_celsius_per_timestep` with the int 0 but declares it a float; the
    /// record states the dataclass's float kind, so `get_state` reports 0.0 without reading the hand-over's kinds.
    pub struct SimpleWaterStorageState {
        /// The buffer's temperature at the start of the step, in °C.
        mean_water_temperature_in_celsius: f64,
        /// The temperature the buffer lost over the last step, in K.
        temperature_loss_in_celsius_per_timestep: f64,
        /// The standby loss of the last step, in W.
        heat_loss_in_watt: f64,
    }
}

hisim_component::python_enum! {
    /// `PositionHotWaterStorageInSystemSetup`: whether the buffer stands parallel to or in series with its heat source.
    ///
    /// Every member carries its own name as its value, so a realized configuration's wire spelling is the member's
    /// name. Only the parallel position declares the four generator inputs and checks the secondary charging
    /// circuit's wiring.
    pub enum PositionHotWaterStorageInSystemSetup = "PositionHotWaterStorageInSystemSetup" {
        ParallelToHeatSource = ("PARALLEL_TO_HEAT_SOURCE", "PARALLEL_TO_HEAT_SOURCE", ["PARALLEL_TO_HEAT_SOURCE"]),
        SeriesToHeatSource = ("SERIES_TO_HEAT_SOURCE", "SERIES_TO_HEAT_SOURCE", ["SERIES_TO_HEAT_SOURCE"]),
    }
}

impl PositionHotWaterStorageInSystemSetup {
    /// `SimpleHotWaterStorage.__init__`: whether the buffer stands parallel to its heat source.
    pub fn is_parallel(self) -> bool {
        matches!(self, Self::ParallelToHeatSource)
    }
}

/// `SimpleHotWaterStorageConfig.volume_heating_water_storage_in_liter`: a sizable field `build()` reads.
pub(crate) const VOLUME_FIELD: &str = "volume_heating_water_storage_in_liter";

/// `SimpleHotWaterStorageConfig.installation_location`: a sizable field `__init__` reads.
pub(crate) const LOCATION_FIELD: &str = "installation_location";

/// `SimpleHotWaterStorageConfig`: the realized fields `SimpleHotWaterStorage.__init__` and `build()` read.
///
/// The configuration's decoding, the validation of `component_id` and the laws that size the volume and the
/// installation location belong to Python's configuration reader: a whole component's hand-over carries them resolved.
/// The cost, lifetime and `sizing_option` fields are read by the report and the sizing law, not by the component.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SimpleHotWaterStorageConfig {
    /// Heat lost per square metre of surface and kelvin of difference, in W/(m² K).
    pub heat_transfer_coefficient_in_watt_per_m2_per_kelvin: f64,
    /// Whether the buffer has a heat exchanger, which chooses the node model over the mass-mixing law.
    pub heat_exchanger_is_present: bool,
    /// Where the buffer stands in the system, which decides its generator inputs.
    pub position_hot_water_storage_in_system: PositionHotWaterStorageInSystemSetup,
    /// The vessel's realized volume, in l.
    pub volume_heating_water_storage_in_liter: f64,
    /// Where the vessel stands in the building, which decides the surroundings and the loss's destination.
    pub installation_location: InstallationLocation,
}

impl SimpleHotWaterStorageConfig {
    /// `LITRES_PER_KILOWATT_BY_SIZING_OPTION`: the buffer volume per installed generator kilowatt, in l/kW.
    pub const LITRES_PER_KILOWATT_BY_SIZING_OPTION: [(&'static str, f64); 5] = [
        ("SIZE_ACCORDING_TO_HEAT_PUMP", 50.0),
        ("SIZE_ACCORDING_TO_GENERAL_HEATING_SYSTEM", 20.0),
        ("SIZE_ACCORDING_TO_PELLET_HEATING", 40.0),
        ("SIZE_ACCORDING_TO_WOOD_CHIP_HEATING", 50.0),
        ("SIZE_ACCORDING_TO_GAS_HEATER", 20.0),
    ];

    /// `1e3` of `_buffer_volume_in_liter`: watt per kilowatt.
    pub const WATT_PER_KILOWATT: f64 = 1e3;

    /// Read the realized configuration's fields, in the order the dataclass declares them.
    ///
    /// A float field is read with [`Fields::f64_or_nan`] because strict JSON writes a NaN as `null`; an enum's wire
    /// spelling is mapped to the Rust enum, and an unknown one is refused.
    ///
    /// # Errors
    /// A `ValueError` refusal if a field is missing, of another type, or names no member of its enum.
    pub fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        Ok(Self {
            heat_transfer_coefficient_in_watt_per_m2_per_kelvin: fields
                .f64_or_nan("heat_transfer_coefficient_in_watt_per_m2_per_kelvin")?,
            heat_exchanger_is_present: fields.bool("heat_exchanger_is_present")?,
            position_hot_water_storage_in_system: fields
                .wire_enum::<PositionHotWaterStorageInSystemSetup>("position_hot_water_storage_in_system")?,
            volume_heating_water_storage_in_liter: fields.f64_or_nan(VOLUME_FIELD)?,
            installation_location: fields.wire_enum::<InstallationLocation>(LOCATION_FIELD)?,
        })
    }
}

/// The constants `SimpleHotWaterStorage.build()` derives from the configuration and the run's step length.
///
/// Python stores them as attributes of the component; the step reads them all, so every one is derived here with
/// Python's operations in Python's order.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct StorageConstants {
    /// `self.seconds_per_timestep`: the run's step length, in s.
    pub seconds_per_timestep: f64,
    /// `M = rho V`, the mass of water the vessel holds, in kg.
    pub water_mass_in_storage_in_kg: f64,
    /// The vessel's surface, in m².
    pub storage_surface_in_m2: f64,
    /// `C = M c`, the vessel's heat capacity, in J/K.
    pub heat_capacity_in_joule_per_kelvin: f64,
    /// `UA = h A`, the standby loss coefficient, in W/K.
    pub heat_loss_coefficient_in_watt_per_kelvin: f64,
    /// The configured heat transfer coefficient, in W/(m² K).
    pub heat_transfer_coefficient_in_watt_per_m2_per_kelvin: f64,
    /// The mixing factor of the water the vessel holds, dimensionless.
    pub factor_for_water_storage_portion: f64,
    /// The mixing factor of the incoming water, dimensionless.
    pub factor_for_water_input_portion: f64,
    /// Whether the buffer has a heat exchanger: the model switch.
    pub heat_exchanger_is_present: bool,
}

/// `SimpleHotWaterStorage.build`: derive the vessel's constants from the configuration and the step length.
///
/// Python multiplies the realized volume by water's density at 40 °C, computes the surface of a cylinder four radii
/// high, then `C = M c` and `UA = h A`. With a heat exchanger the mixing factors are the ints 1 and 0; without one
/// they follow from the step length.
///
/// # Errors
/// A `ValueError` refusal for a negative step length, where `calculate_mixing_factor_for_water_temperature_outputs`
/// refuses one.
fn build(config: &SimpleHotWaterStorageConfig, seconds_per_timestep: f64) -> Result<StorageConstants, Refusal> {
    let volume_in_liter = config.volume_heating_water_storage_in_liter;
    let water_mass_in_storage_in_kg = hydronics::WATER_DENSITY_KG_PER_LITER * volume_in_liter;
    let heat_transfer_coefficient_in_watt_per_m2_per_kelvin =
        config.heat_transfer_coefficient_in_watt_per_m2_per_kelvin;
    let storage_surface_in_m2 = calculate_surface_area_of_storage(volume_in_liter);
    let heat_capacity_in_joule_per_kelvin = water_mass_in_storage_in_kg * hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K;
    let heat_loss_coefficient_in_watt_per_kelvin =
        heat_transfer_coefficient_in_watt_per_m2_per_kelvin * storage_surface_in_m2;
    let heat_exchanger_is_present = config.heat_exchanger_is_present;
    let (factor_for_water_storage_portion, factor_for_water_input_portion) = if heat_exchanger_is_present {
        (1.0, 0.0)
    } else {
        calculate_mixing_factor_for_water_temperature_outputs(seconds_per_timestep)?
    };
    Ok(StorageConstants {
        seconds_per_timestep,
        water_mass_in_storage_in_kg,
        storage_surface_in_m2,
        heat_capacity_in_joule_per_kelvin,
        heat_loss_coefficient_in_watt_per_kelvin,
        heat_transfer_coefficient_in_watt_per_m2_per_kelvin,
        factor_for_water_storage_portion,
        factor_for_water_input_portion,
        heat_exchanger_is_present,
    })
}

/// The derived constants and refusals of `SimpleHotWaterStorage.__init__` before it declares a port.
///
/// `Component::declare` runs the same checks as `from_handover`, so a configuration Python's constructor refuses
/// cannot declare a system. `build()` refuses a negative step for a buffer without a heat exchanger; with one, the
/// mixed-node safety check and hydronics' check of the node's constants follow it.
///
/// # Errors
/// A `ValueError` for a step the mixing factors cannot take, a `MixedNodeStepTooLongError` for coarse steps the
/// buffer would iterate as a mixed node, or one of hydronics' refusals of the node's constants.
pub(crate) fn constructor_checks(
    config: &SimpleHotWaterStorageConfig,
    parameters: &SimulationParameters,
    component_name: &str,
) -> Result<StorageConstants, Refusal> {
    let seconds_per_timestep = parameters.seconds_per_timestep as f64;
    let constants = build(config, seconds_per_timestep)?;
    if constants.heat_exchanger_is_present {
        check_mixed_node_step_is_safe(&MixedNodeStepRequest {
            buffer_name: component_name,
            seconds_per_timestep,
            part_load_above_seconds: parameters.part_load_above_seconds,
        })?;
        hydronics::check_constants(
            constants.heat_loss_coefficient_in_watt_per_kelvin,
            seconds_per_timestep,
            constants.heat_capacity_in_joule_per_kelvin,
        )?;
    }
    Ok(constants)
}

/// `SimpleWaterStorage.calculate_surface_area_of_storage`: the surface of a cylinder four radii high, in m².
///
/// `V = 4 pi r³` gives the radius, then `2 pi r h` is the lateral surface and `pi r²` one circular face. Every
/// operation keeps Python's order, including `np.pi` as a plain float and Python's `** (1 / 3)` and `r ** 2`.
fn calculate_surface_area_of_storage(storage_volume_in_liter: f64) -> f64 {
    let storage_volume_in_m3 = storage_volume_in_liter * CUBIC_METERS_PER_LITER;
    let radius_of_storage_in_m = (storage_volume_in_m3 / (HEIGHT_IN_RADII * PI)).powf(CUBE_ROOT_EXPONENT);
    let lateral_surface_in_m2 = 2.0 * radius_of_storage_in_m * PI * (HEIGHT_IN_RADII * radius_of_storage_in_m);
    let circle_surface_in_m2 = PI * radius_of_storage_in_m.powf(2.0);
    lateral_surface_in_m2 + 2.0 * circle_surface_in_m2
}

/// `SimpleWaterStorage.calculate_mixing_factor_for_water_temperature_outputs`: the two factors of a stratified tank.
///
/// A step of at most an hour keeps a fraction `dt / 3600` of the stored water; a longer one keeps all of it. A
/// negative step is refused, as is a NaN, which fails every comparison.
///
/// # Errors
/// A `ValueError` refusal with Python's message for a step length Python's else branch reaches.
#[allow(clippy::manual_range_contains)] // Python's `0 <= dt <= 3600`: keep the chain whose NaN reaches the refusal.
fn calculate_mixing_factor_for_water_temperature_outputs(seconds_per_timestep: f64) -> Result<(f64, f64), Refusal> {
    if 0.0 <= seconds_per_timestep && seconds_per_timestep <= SECONDS_PER_HOUR {
        let factor_for_water_storage_portion = seconds_per_timestep / SECONDS_PER_HOUR;
        let factor_for_water_input_portion = 1.0 - factor_for_water_storage_portion;
        Ok((factor_for_water_storage_portion, factor_for_water_input_portion))
    } else if seconds_per_timestep > SECONDS_PER_HOUR {
        Ok((1.0, 0.0))
    } else {
        Err(Refusal::value_error("unknown value for seconds per timestep"))
    }
}

/// The keyword-only values of `SimpleHotWaterStorage.check_mixed_node_step_is_safe`.
#[derive(Debug, Clone, Copy)]
struct MixedNodeStepRequest<'a> {
    /// The buffer's component name, for the message.
    buffer_name: &'a str,
    /// The run's step length, in s.
    seconds_per_timestep: f64,
    /// The run's part-load threshold, in s.
    part_load_above_seconds: f64,
}

/// `SimpleHotWaterStorage.check_mixed_node_step_is_safe`: refuse a mixed node over a step longer than 600 s.
///
/// A step above the longest safe one and at or below the part-load threshold would iterate a mixed node whose circuits
/// run whole steps and overcharge the buffer. Python calls this once, when a buffer with a heat exchanger is built.
///
/// # Errors
/// A `MixedNodeStepTooLongError` refusal with the step length and threshold Python's message names.
fn check_mixed_node_step_is_safe(request: &MixedNodeStepRequest<'_>) -> Result<(), Refusal> {
    let longest_in_seconds = LONGEST_MIXED_NODE_STEP_IN_SECONDS;
    if request.seconds_per_timestep <= longest_in_seconds
        || request.seconds_per_timestep > request.part_load_above_seconds
    {
        return Ok(());
    }
    let buffer_name = request.buffer_name;
    let seconds = python_g(request.seconds_per_timestep);
    let threshold = python_g(request.part_load_above_seconds);
    let longest = python_g(longest_in_seconds);
    let default = python_g(PART_LOAD_ABOVE_SECONDS_DEFAULT);
    Err(Refusal::new(
        "MixedNodeStepTooLongError",
        format!(
            "The space-heating buffer '{buffer_name}' cannot run {seconds} s steps with part_load_above_seconds = \
             {threshold} s. At and below the threshold the buffer iterates as a mixed node and every circuit runs \
             whole steps; above {longest} s the mixed node contracts by up to about 0.7 per pass at 900 s and 0.9 \
             at 3600 s, and whole steps overcharge it (measured +3.2 % space-heating electricity at 900 s and \
             +17.5 % at 3600 s against 60 s). Above the threshold it is a start-of-step node whose generators and \
             heat distribution system run a fraction of the step. Lower part_load_above_seconds below {seconds} s \
             (the default is {default} s), or run with steps of at most {longest} s."
        ),
    ))
}

/// Python's `{value:g}` for the step lengths and thresholds a refusal names: a whole number has no fractional part.
///
/// The general format's scientific spelling of very large or very small numbers cannot arise from a run's step
/// length or its part-load threshold; a non-finite value keeps Python's `repr` spelling.
fn python_g(value: f64) -> String {
    if value.fract() == 0.0 {
        format!("{value:.0}")
    } else {
        py_float_repr(value)
    }
}

/// `SimpleWaterStorage.SURROUNDING_TEMPERATURE_INPUT_BY_LOCATION`: the temperature input a location's buffer reads.
///
/// `add_surrounding_temperature_inputs` declares all three inputs and returns this one by the location, so the
/// constructor needs no hand-written name from the hand-over.
pub fn surrounding_temperature_port(installation_location: InstallationLocation, inputs: &StorageInputs) -> InputPort {
    match installation_location {
        InstallationLocation::HeatedZone => inputs.indoor_air_temperature_in_celsius,
        InstallationLocation::UnheatedSpace => inputs.unheated_cellar_temperature_in_celsius,
        InstallationLocation::Outdoors => inputs.outside_air_temperature_in_celsius,
    }
}

/// `SimpleHotWaterStorage.i_prepare_simulation`: refuse a secondary charging circuit wired by half.
///
/// Python reads `src_object_name` of the coil's mass-flow and supply-temperature inputs; a whole component's
/// interface carries which inputs are connected instead. Both wired is a circuit, neither wired is no circuit.
///
/// # Errors
/// A `CoilWiredByHalfError` refusal naming the wired and the unwired input.
fn refuse_a_coil_wired_by_half(generator_inputs: GeneratorInputs, component_name: &str) -> Result<(), Refusal> {
    let mass_flow = generator_inputs.water_mass_flow_rate_secondary_heat_generator_input;
    let temperature = generator_inputs.water_temperature_secondary_heat_generator_input;
    let mass_flow_is_wired = mass_flow.is_connected();
    let temperature_is_wired = temperature.is_connected();
    if mass_flow_is_wired == temperature_is_wired {
        return Ok(());
    }
    let (wired, unwired) = if mass_flow_is_wired { (mass_flow, temperature) } else { (temperature, mass_flow) };
    Err(Refusal::new(
        "CoilWiredByHalfError",
        format!(
            "The storage '{component_name}' has its input '{}' wired but its input '{}' not wired. A charging \
             circuit needs both '{}' and '{}': wire '{}' to the same generator's matching output, or wire neither.",
            wired.name, unwired.name, mass_flow.name, temperature.name, unwired.name
        ),
    ))
}

/// `hisim.hydronics.Inflow`: one stream entering a water node.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Inflow {
    /// The stream's mass flow, in kg/s.
    pub mass_flow_kg_per_s: f64,
    /// The stream's temperature, in °C.
    pub temperature_c: f64,
}

impl Inflow {
    /// `Inflow(0.0, 0.0)`: the generator streams of a buffer in series with its heat source.
    pub fn none() -> Self {
        Self { mass_flow_kg_per_s: 0.0, temperature_c: 0.0 }
    }

    /// The pair `hydronics.MixedNode.step` reads the inflow as.
    pub fn as_pair(self) -> (f64, f64) {
        (self.mass_flow_kg_per_s, self.temperature_c)
    }
}

/// `StartOfStepNodeStep`: one step of a start-of-step node, in J and °C.
///
/// A start-of-step node books every circuit on its temperature at the start of the step `T0`; its end temperature
/// is `T0` plus the net heat over its heat capacity. It neither clips nor refuses an end temperature that runs away.
#[derive(Debug, Clone, PartialEq)]
pub struct StartOfStepNodeStep {
    /// The node's temperature at the end of the step, in °C.
    pub t_end_c: f64,
    /// The heat each inflow brought over the step, in J, in the order of the inflows.
    pub heat_in_j_per_inflow: [f64; NUMBER_OF_CIRCUITS],
    /// The heat the node lost to its surroundings over the step, in J.
    pub loss_j: f64,
    /// The heat taken out of the node directly over the step, in J; zero for this buffer.
    pub heat_drawn_j: f64,
}

/// The keyword-only values of `SimpleHotWaterStorage.start_of_step_node_step`.
#[derive(Debug, Clone, Copy)]
pub struct StartOfStepNodeRequest {
    /// The node's temperature at the start of the step, in °C.
    pub t0_c: f64,
    /// The streams entering the node, in the circuits' order.
    pub inflows: [Inflow; NUMBER_OF_CIRCUITS],
    /// The loss coefficient to `t_amb_c`, in W/K.
    pub ua_w_per_k: f64,
    /// The temperature the node loses heat to, in °C.
    pub t_amb_c: f64,
    /// The step duration, in s.
    pub dt_s: f64,
    /// The node's heat capacity, in J/K.
    pub heat_capacity_j_per_k: f64,
    /// Heat taken out of the node directly, not by a stream, in W.
    pub heat_drawn_w: f64,
}

/// The keyword-only values of `SimpleHotWaterStorage.publish_node_step`.
#[derive(Debug, Clone, Copy)]
struct NodeStepPublication {
    /// The buffer's temperature at the start of the step, in °C.
    start_temperature_in_celsius: f64,
    /// The temperature published on the three circuit ports, in °C: the step mean or the start temperature.
    circuit_temperature_in_celsius: f64,
    /// The buffer's temperature at the end of the step, in °C.
    end_temperature_in_celsius: f64,
    /// The end temperature had each circuit exchanged nothing, in °C, in the circuits' order.
    end_temperatures_without_circuit_in_celsius: [f64; NUMBER_OF_CIRCUITS],
    /// The heat each circuit brought over the step, in J, in the circuits' order.
    heats_in_joule: [f64; NUMBER_OF_CIRCUITS],
    /// The standby loss over the step, in J.
    loss_in_joule: f64,
}

/// The inputs of one mass-mixing step, read once and in the order `simulate_stratification_path` reads them.
#[derive(Debug, Clone, Copy)]
struct StratificationInputs {
    /// The controller state: 1 while the primary generator delivers, 0 while it does not.
    state_controller: f64,
    /// The buffer's temperature at the start of the step, in °C.
    start_temperature_in_celsius: f64,
    /// The distribution system's return temperature, in °C.
    water_temperature_from_heat_distribution_system_in_celsius: f64,
    /// The distribution system's mass flow, in kg/s.
    water_mass_flow_rate_from_hds_in_kg_per_second: f64,
    /// The primary generator's supply temperature, in °C.
    water_temperature_from_heat_generator_in_celsius: f64,
    /// The primary generator's mass flow, in kg/s.
    water_mass_flow_rate_from_heat_generator_in_kg_per_second: f64,
    /// The secondary generator's supply temperature, in °C.
    water_temperature_from_secondary_heat_generator_in_celsius: f64,
    /// The secondary generator's mass flow, in kg/s.
    water_mass_flow_rate_from_secondary_heat_generator_in_kg_per_second: f64,
}

/// The masses of the three water flows of one mass-mixing step, in kg.
#[derive(Debug, Clone, Copy)]
struct StratificationMasses {
    /// The primary generator's input water, in kg.
    from_heat_generator_in_kg: f64,
    /// The secondary generator's input water, in kg.
    from_secondary_heat_generator_in_kg: f64,
    /// The distribution system's input water, in kg.
    from_heat_distribution_system_in_kg: f64,
}

/// The energies of one mass-mixing step, in Wh.
#[derive(Debug, Clone, Copy)]
struct StratificationEnergies {
    /// The heat the buffer holds at its new mean temperature, in Wh.
    in_storage_in_watt_hour: f64,
    /// The change of the heat the buffer holds, in Wh.
    increase_in_storage_in_watt_hour: f64,
    /// The primary circuit's input water energy, in Wh.
    from_heat_generator_in_watt_hour: f64,
    /// The secondary circuit's input water energy, in Wh.
    from_secondary_heat_generator_in_watt_hour: f64,
    /// The distribution circuit's input water energy, in Wh.
    from_heat_distribution_in_watt_hour: f64,
}

/// The powers of one mass-mixing step, in W.
#[derive(Debug, Clone, Copy)]
struct StratificationPowers {
    /// The distribution circuit's power, in W.
    heat_distribution_in_watt: f64,
    /// The primary circuit's power, in W.
    from_heat_generator_in_watt: f64,
    /// The secondary circuit's power, in W.
    from_secondary_heat_generator_in_watt: f64,
}

/// The three outlet temperatures of one mass-mixing step, in °C.
#[derive(Debug, Clone, Copy)]
struct StratifiedOutlets {
    /// The supply to the distribution system, in °C.
    to_heat_distribution_in_celsius: f64,
    /// The return to the primary generator, in °C.
    to_heat_generator_in_celsius: f64,
    /// The return to the secondary generator, in °C.
    to_secondary_heat_generator_in_celsius: f64,
}

/// Everything one mass-mixing step publishes, computed before any output is set.
///
/// The mixed mean temperature is not here: Python sets `self.mean_water_temperature_in_water_storage_in_celsius`
/// before it publishes, and reads that attribute again to subtract the standby loss.
#[derive(Debug, Clone, Copy)]
struct StratificationResults {
    /// The step's inputs and start temperature.
    values: StratificationInputs,
    /// The energies of the step, in Wh.
    energies: StratificationEnergies,
    /// The powers of the step, in W.
    powers: StratificationPowers,
    /// The three outlet temperatures of the step, in °C.
    outlets: StratifiedOutlets,
    /// The standby loss the step publishes: the state's loss from the step before, in W.
    standby_heat_loss_in_watt: f64,
}

/// The masses of the two water flows `calculate_masses_of_water_flows` is called with, in kg/s and s.
#[derive(Debug, Clone, Copy)]
struct WaterMassFlowsRequest {
    /// The first flow, in kg/s: the primary generator's, or the secondary generator's in the second call.
    water_mass_flow_rate_from_heat_generator_in_kg_per_second: f64,
    /// The second flow, in kg/s: the distribution system's in both calls; its mass is discarded in the second.
    water_mass_flow_rate_of_secondary_side_in_kg_per_second: f64,
    /// The step length, in s.
    seconds_per_timestep: f64,
}

/// The values of `SimpleWaterStorage.calculate_mean_water_temperature_in_water_storage`.
#[derive(Debug, Clone, Copy)]
struct MeanTemperatureRequest {
    /// The distribution system's return temperature, in °C.
    water_temperature_input_of_secondary_side_in_celsius: f64,
    /// The primary generator's supply temperature, in °C.
    water_temperature_from_heat_generator_in_celsius: f64,
    /// The primary generator's input water mass, in kg.
    mass_of_input_water_flows_from_heat_generator_in_kg: f64,
    /// The distribution system's input water mass, in kg.
    mass_of_input_water_flows_of_secondary_side_in_kg: f64,
    /// The water mass the buffer holds, in kg.
    water_mass_in_storage_in_kg: f64,
    /// The buffer's temperature at the start of the step, in °C.
    previous_mean_water_temperature_in_water_storage_in_celsius: f64,
    /// The secondary generator's supply temperature, in °C.
    water_temperature_from_secondary_heat_generator_in_celsius: f64,
    /// The secondary generator's input water mass, in kg.
    mass_of_input_water_flows_from_secondary_heat_generator_in_kg: f64,
}

/// The values of `SimpleWaterStorage.calculate_water_output_temperature`.
#[derive(Debug, Clone, Copy)]
struct WaterOutputTemperatureRequest {
    /// The buffer's temperature at the start of the step, in °C.
    mean_water_temperature_in_water_storage_in_celsius: f64,
    /// The mixing factor of the incoming water, dimensionless.
    mixing_factor_water_input_portion: f64,
    /// The mixing factor of the water the buffer holds, dimensionless.
    mixing_factor_water_storage_portion: f64,
    /// The temperature of the incoming water, in °C.
    water_input_temperature_in_celsius: f64,
}

/// The values of `SimpleWaterStorage.calculate_thermal_power_of_water_flow`.
#[derive(Debug, Clone, Copy)]
struct ThermalPowerRequest {
    /// The circuit's mass flow, in kg/s.
    water_mass_flow_in_kg_per_s: f64,
    /// The circuit's cold temperature, in °C.
    water_temperature_cold_in_celsius: f64,
    /// The circuit's hot temperature, in °C.
    water_temperature_hot_in_celsius: f64,
}

/// The values of `SimpleWaterStorage.calculate_heat_loss_and_temperature_loss`.
#[derive(Debug, Clone, Copy)]
struct HeatLossRequest {
    /// The buffer's surface, in m².
    storage_surface_in_m2: f64,
    /// The buffer's mean temperature after mixing, in °C.
    mean_water_temperature_in_water_storage_in_celsius: f64,
    /// The heat transfer coefficient, in W/(m² K).
    heat_transfer_coefficient_in_watt_per_m2_per_kelvin: f64,
    /// The temperature of the surroundings, in °C.
    ambient_temperature_in_celsius: f64,
    /// The water mass the buffer holds, in kg.
    mass_in_storage_in_kg: f64,
}

/// The space-heating buffer's step: everything `i_simulate`, `i_save_state` and `i_restore_state` read and write.
#[derive(Debug, Clone)]
pub struct HotWaterStorageTwin {
    /// The run's step length, in s; Python's `self.seconds_per_timestep` is an int.
    seconds_per_timestep: f64,
    /// The buffer's heat capacity `C = M c`, in J/K, as `build()` computed it.
    heat_capacity_in_joule_per_kelvin: f64,
    /// The standby loss coefficient `UA`, in W/K, as `build()` computed it.
    heat_loss_coefficient_in_watt_per_kelvin: f64,
    /// The water mass the buffer holds, in kg, as `build()` computed it.
    water_mass_in_storage_in_kg: f64,
    /// The buffer's surface, in m², as `build()` computed it.
    storage_surface_in_m2: f64,
    /// The heat transfer coefficient, in W/(m² K).
    heat_transfer_coefficient_in_watt_per_m2_per_kelvin: f64,
    /// The mixing factor of the water the buffer holds, dimensionless.
    factor_for_water_storage_portion: f64,
    /// The mixing factor of the incoming water, dimensionless.
    factor_for_water_input_portion: f64,
    /// Whether the buffer has its heat exchanger: the model switch, chosen once in `build()`.
    heat_exchanger_is_present: bool,
    /// Whether the buffer runs as a start-of-step node: the model switch, chosen once from the part-load threshold.
    runs_start_of_step_node: bool,
    /// Whether the buffer stands parallel to its heat source, which decides its generator inputs and streams.
    parallel: bool,
    /// Whether the standby heat goes to `HeatToHeatedZoneInWatt` instead of `HeatLossInWatt`.
    releases_into_heated_zone: bool,
    /// The state between steps and the copy saved at the start of the step, which every pass restores.
    state: Memento<SimpleWaterStorageState>,
    /// The mean temperature `i_doublecheck` reads, outside the state dataclass and not saved or restored.
    mean_water_temperature_in_water_storage_in_celsius: f64,
    /// The inputs every configuration declares.
    inputs: StorageInputs,
    /// The four generator inputs, declared only in the parallel position.
    generator_inputs: Option<GeneratorInputs>,
    /// The one of the three surrounding temperature inputs the installation location picks.
    surrounding_temperature: InputPort,
    /// The outputs every configuration declares.
    outputs: StorageOutputs,
    /// The three end temperatures had one circuit exchanged nothing.
    end_of_step_without_circuit_outputs: EndOfStepWithoutCircuitOutputs,
}

/// `SimpleHotWaterStorage`'s post-processing methods (bead 4fhq.37.3). The Python class does not declare
/// `MODELS_NO_DEVICE`, so the buffer reports its entries and costs rather than taking the deviceless defaults;
/// [`crate::kpis`] holds the port of each method and of the two base-class functions its KPI method calls.
impl ComponentKpis for HotWaterStorageTwin {
    /// `get_component_kpi_entries`: the standby heat loss entry, if both released-heat outputs are in the results.
    ///
    /// # Errors
    /// None: the KPI method only reads the run's own result columns, and a missing column reports no entry.
    fn get_component_kpi_entries(&self, run: &ComponentRun<'_>) -> Result<Vec<KpiEntry>, Refusal> {
        crate::kpis::component_kpi_entries(run)
    }

    /// `get_cost_opex`: zero energy costs and the capital costs' maintenance over the simulated period.
    ///
    /// # Errors
    /// The refusal of the capital costs, which `self.calc_maintenance_cost()` reads.
    fn get_cost_opex(&self, run: &ComponentRun<'_>) -> Result<OpexCostDataClass, Refusal> {
        crate::kpis::cost_opex::<Self>(run)
    }

    /// `get_cost_capex`: the buffer's device costs per litre, written back into the configuration.
    ///
    /// # Errors
    /// Python's `ConfigSizingError` for an unresolved volume, or the shared capex helper's refusal of the
    /// configuration or the device cost table.
    fn get_cost_capex(config: &mut Fields, parameters: &SimulationParameters) -> Result<CapexCostDataClass, Refusal> {
        crate::kpis::cost_capex(config, parameters)
    }
}

impl Component for HotWaterStorageTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        // `SimpleHotWaterStorage.__init__` reads the configuration, builds the constants and the state, then declares
        // its ports; `i_prepare_simulation` checks the secondary circuit once the component has been wired.
        let config = SimpleHotWaterStorageConfig::from_fields(&handover.config)?;
        let parameters = handover.parameters()?;
        let constants = constructor_checks(&config, parameters, &handover.component_name)?;
        let runs_start_of_step_node = parameters.runs_part_load();
        let parallel = config.position_hot_water_storage_in_system.is_parallel();
        let inputs = StorageInputs::bind(handover)?;
        let generator_inputs = parallel.then(|| GeneratorInputs::bind(handover)).transpose()?;
        let surrounding_temperature = surrounding_temperature_port(config.installation_location, &inputs);
        let outputs = StorageOutputs::bind(handover)?;
        let end_of_step_without_circuit_outputs = EndOfStepWithoutCircuitOutputs::bind(handover)?;
        if let Some(ports) = generator_inputs {
            refuse_a_coil_wired_by_half(ports, &handover.component_name)?;
        }
        let initial = SimpleWaterStorageState {
            mean_water_temperature_in_celsius: INITIAL_TEMPERATURE_IN_CELSIUS,
            // Python passes the int 0 here but declares the field a float, so the snapshot reports 0.0.
            temperature_loss_in_celsius_per_timestep: 0.0,
            heat_loss_in_watt: 0.0,
        };
        Ok(Self {
            seconds_per_timestep: constants.seconds_per_timestep,
            heat_capacity_in_joule_per_kelvin: constants.heat_capacity_in_joule_per_kelvin,
            heat_loss_coefficient_in_watt_per_kelvin: constants.heat_loss_coefficient_in_watt_per_kelvin,
            water_mass_in_storage_in_kg: constants.water_mass_in_storage_in_kg,
            storage_surface_in_m2: constants.storage_surface_in_m2,
            heat_transfer_coefficient_in_watt_per_m2_per_kelvin: constants
                .heat_transfer_coefficient_in_watt_per_m2_per_kelvin,
            factor_for_water_storage_portion: constants.factor_for_water_storage_portion,
            factor_for_water_input_portion: constants.factor_for_water_input_portion,
            heat_exchanger_is_present: constants.heat_exchanger_is_present,
            runs_start_of_step_node,
            parallel,
            releases_into_heated_zone: config.installation_location.releases_into_heated_zone(),
            state: Memento::from_initial_state(initial),
            mean_water_temperature_in_water_storage_in_celsius: INITIAL_TEMPERATURE_IN_CELSIUS,
            inputs,
            generator_inputs,
            surrounding_temperature,
            outputs,
            end_of_step_without_circuit_outputs,
        })
    }

    fn simulate(&mut self, _step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        self.pass_the_flows_on(inputs, outputs);
        if !self.heat_exchanger_is_present {
            self.simulate_stratification_path(inputs, outputs)
        } else if self.runs_start_of_step_node {
            self.simulate_start_of_step_node(inputs, outputs)
        } else {
            self.simulate_mixed_node(inputs, outputs)
        }
    }

    fn save_state(&mut self) {
        self.state.save();
    }

    fn restore_state(&mut self) {
        self.state.restore();
    }

    fn get_state(&self) -> Vec<(String, StateValue)> {
        let mut entries = Vec::with_capacity(2 * SimpleWaterStorageState::FIELDS.len() + 1);
        self.state.push_entries(&mut entries);
        entries.push((
            MEAN_WATER_TEMPERATURE_PATH.to_string(),
            self.mean_water_temperature_in_water_storage_in_celsius.to_state_value(),
        ));
        entries
    }

    fn set_state(&mut self, path: &str, value: &StateValue) -> Result<(), Refusal> {
        if path == MEAN_WATER_TEMPERATURE_PATH {
            self.mean_water_temperature_in_water_storage_in_celsius = f64::from_state_value(value, path)?;
            return Ok(());
        }
        self.state.set(path, value)?;
        Ok(())
    }

    /// `SimpleHotWaterStorage.__init__`'s declaration, from the realized configuration and the run's parameters alone.
    ///
    /// # Errors
    /// The refusals of Python's `__init__`: an unresolved sized field, an unknown configuration spelling or a
    /// missing field, a step the mixing factors cannot take, and the mixed-node and hydronics checks.
    fn declare(config: &Fields, parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
        crate::declaration::declare(config, parameters)
    }
}

impl HotWaterStorageTwin {
    /// `pass_the_flows_on`: publish each loop's flow as it arrived, in kg/s.
    ///
    /// A buffer moves no water. In series with its heat source it has no generator inputs and publishes 0 kg/s on
    /// both generator flows.
    fn pass_the_flows_on(&self, inputs: &[f64], outputs: &mut Outputs) {
        let (primary, secondary) = match self.generator_inputs {
            Some(ports) => (
                ports.water_mass_flow_rate_heat_generator_input.value(inputs),
                ports.water_mass_flow_rate_secondary_heat_generator_input.value(inputs),
            ),
            None => (0.0, 0.0),
        };
        outputs.set(self.outputs.water_mass_flow_rate_to_heat_generator, primary);
        outputs.set(self.outputs.water_mass_flow_rate_to_secondary_heat_generator, secondary);
        outputs.set(
            self.outputs.water_mass_flow_rate_to_heat_distribution_system,
            self.inputs.water_mass_flow_rate_heat_distribution_system_input.value(inputs),
        );
    }

    /// `circuit_inflows`: the three streams entering the buffer, in the order primary generator, secondary
    /// generator, heat distribution.
    fn circuit_inflows(&self, inputs: &[f64]) -> [Inflow; NUMBER_OF_CIRCUITS] {
        let (primary, secondary) = match self.generator_inputs {
            Some(ports) => (
                Inflow {
                    mass_flow_kg_per_s: ports.water_mass_flow_rate_heat_generator_input.value(inputs),
                    temperature_c: ports.water_temperature_heat_generator_input.value(inputs),
                },
                Inflow {
                    mass_flow_kg_per_s: ports.water_mass_flow_rate_secondary_heat_generator_input.value(inputs),
                    temperature_c: ports.water_temperature_secondary_heat_generator_input.value(inputs),
                },
            ),
            None => (Inflow::none(), Inflow::none()),
        };
        let distribution = Inflow {
            mass_flow_kg_per_s: self.inputs.water_mass_flow_rate_heat_distribution_system_input.value(inputs),
            temperature_c: self.inputs.water_temperature_heat_distribution_system_input.value(inputs),
        };
        [primary, secondary, distribution]
    }

    /// `simulate_mixed_node`: integrate the fully mixed buffer and publish its step mean on the circuit ports.
    fn simulate_mixed_node(&mut self, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        let start_temperature_in_celsius = self.state.current.mean_water_temperature_in_celsius;
        let inflows = self.circuit_inflows(inputs);
        let node = hydronics::mixed_node_step(
            start_temperature_in_celsius,
            &inflows.map(Inflow::as_pair),
            self.heat_loss_coefficient_in_watt_per_kelvin,
            self.surrounding_temperature.value(inputs),
            self.seconds_per_timestep,
            self.heat_capacity_in_joule_per_kelvin,
        )?;
        let heats_in_joule: [f64; NUMBER_OF_CIRCUITS] = node.heat_in_j_per_inflow.try_into().map_err(|_| {
            Refusal::value_error("The mixed node returned a heat for a circuit the buffer does not have.")
        })?;
        self.publish_node_step(
            inputs,
            outputs,
            NodeStepPublication {
                start_temperature_in_celsius,
                circuit_temperature_in_celsius: node.t_mean_c,
                end_temperature_in_celsius: node.t_end_c,
                end_temperatures_without_circuit_in_celsius: [node.t_end_c; NUMBER_OF_CIRCUITS],
                heats_in_joule,
                loss_in_joule: node.loss_j,
            },
        );
        Ok(())
    }

    /// `simulate_start_of_step_node`: book every circuit on the buffer's start temperature.
    fn simulate_start_of_step_node(&mut self, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        let start_temperature_in_celsius = self.state.current.mean_water_temperature_in_celsius;
        let node = start_of_step_node_step(&StartOfStepNodeRequest {
            t0_c: start_temperature_in_celsius,
            inflows: self.circuit_inflows(inputs),
            ua_w_per_k: self.heat_loss_coefficient_in_watt_per_kelvin,
            t_amb_c: self.surrounding_temperature.value(inputs),
            dt_s: self.seconds_per_timestep,
            heat_capacity_j_per_k: self.heat_capacity_in_joule_per_kelvin,
            heat_drawn_w: HEAT_DRAWN_IN_WATT,
        })?;
        let end_without = node
            .heat_in_j_per_inflow
            .map(|heat_in_joule| node.t_end_c - heat_in_joule / self.heat_capacity_in_joule_per_kelvin);
        self.publish_node_step(
            inputs,
            outputs,
            NodeStepPublication {
                start_temperature_in_celsius,
                circuit_temperature_in_celsius: start_temperature_in_celsius,
                end_temperature_in_celsius: node.t_end_c,
                end_temperatures_without_circuit_in_celsius: end_without,
                heats_in_joule: node.heat_in_j_per_inflow,
                loss_in_joule: node.loss_j,
            },
        );
        Ok(())
    }

    /// `publish_node_step`: publish one node step of either model and end the step at its end temperature.
    fn publish_node_step(&mut self, inputs: &[f64], outputs: &mut Outputs, publication: NodeStepPublication) {
        let [heat_primary_in_joule, heat_secondary_in_joule, heat_distribution_in_joule] = publication.heats_in_joule;
        let joules_per_watt_hour = hydronics::JOULES_PER_WATT_HOUR;
        let dt_in_seconds = self.seconds_per_timestep;
        let ports = self.outputs;
        let end_temperature_in_celsius = publication.end_temperature_in_celsius;
        let start_temperature_in_celsius = publication.start_temperature_in_celsius;
        outputs
            .set(ports.water_temperature_heat_distribution_system_output, publication.circuit_temperature_in_celsius);
        outputs.set(ports.water_temperature_heat_generator_output, publication.circuit_temperature_in_celsius);
        outputs
            .set(ports.water_temperature_secondary_heat_generator_output, publication.circuit_temperature_in_celsius);
        outputs.set(ports.water_temperature_mean, start_temperature_in_celsius);
        outputs.set(ports.water_temperature_at_start_of_step, start_temperature_in_celsius);
        outputs.set(ports.water_temperature_at_end_of_step, end_temperature_in_celsius);
        for (port, end_without) in self
            .end_of_step_without_circuit_outputs
            .as_array()
            .into_iter()
            .zip(publication.end_temperatures_without_circuit_in_celsius)
        {
            outputs.set(port, end_without);
        }
        outputs.set(
            ports.thermal_energy_in_storage,
            self.heat_capacity_in_joule_per_kelvin * end_temperature_in_celsius / joules_per_watt_hour,
        );
        outputs.set(ports.thermal_energy_from_heat_generator, heat_primary_in_joule / joules_per_watt_hour);
        outputs.set(ports.thermal_energy_from_secondary_heat_generator, heat_secondary_in_joule / joules_per_watt_hour);
        outputs.set(
            ports.thermal_energy_input_heat_distribution_system,
            heat_distribution_in_joule / joules_per_watt_hour,
        );
        outputs.set(
            ports.thermal_energy_increase_in_storage,
            self.heat_capacity_in_joule_per_kelvin * (end_temperature_in_celsius - start_temperature_in_celsius)
                / joules_per_watt_hour,
        );
        self.publish_surroundings(inputs, outputs, publication.loss_in_joule / dt_in_seconds);
        outputs.set(ports.thermal_power_heat_distribution, -heat_distribution_in_joule / dt_in_seconds);
        outputs.set(ports.thermal_power_from_heat_generator, heat_primary_in_joule / dt_in_seconds);
        outputs.set(ports.thermal_power_from_secondary_heat_generator, heat_secondary_in_joule / dt_in_seconds);
        self.mean_water_temperature_in_water_storage_in_celsius = end_temperature_in_celsius;
        self.state.current.mean_water_temperature_in_celsius = end_temperature_in_celsius;
        self.state.current.heat_loss_in_watt = publication.loss_in_joule / dt_in_seconds;
        self.state.current.temperature_loss_in_celsius_per_timestep =
            publication.loss_in_joule / self.heat_capacity_in_joule_per_kelvin;
    }

    /// `SimpleWaterStorage.publish_surroundings`: publish the surrounding temperature and the standby loss on the
    /// output of the buffer's location, with 0.0 on the other one.
    fn publish_surroundings(&self, inputs: &[f64], outputs: &mut Outputs, standby_heat_loss_in_watt: f64) {
        outputs.set(self.outputs.surrounding_temperature_output, self.surrounding_temperature.value(inputs));
        if self.releases_into_heated_zone {
            outputs.set(self.outputs.heat_to_heated_zone, standby_heat_loss_in_watt);
            outputs.set(self.outputs.heat_loss, 0.0);
        } else {
            outputs.set(self.outputs.heat_to_heated_zone, 0.0);
            outputs.set(self.outputs.heat_loss, standby_heat_loss_in_watt);
        }
    }

    /// `simulate_stratification_path`: the mass-mixing law of a buffer without a heat exchanger.
    ///
    /// Python's `timestep` and `force_convergence` are deleted on entry: this step does not read them.
    fn simulate_stratification_path(&mut self, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        let results = self.stratification_results(inputs)?;
        self.publish_stratification_outputs(inputs, outputs, &results);
        self.finish_stratification_state(inputs, outputs, &results);
        Ok(())
    }

    /// The values one mass-mixing step publishes, computed from its inputs and the state of this pass.
    fn stratification_results(&mut self, inputs: &[f64]) -> Result<StratificationResults, Refusal> {
        let values = self.stratification_inputs(inputs);
        let masses = calculate_water_masses(self.seconds_per_timestep, &values);
        let mean_temperature_in_celsius = calculate_mean_water_temperature_in_water_storage(MeanTemperatureRequest {
            water_temperature_input_of_secondary_side_in_celsius: values
                .water_temperature_from_heat_distribution_system_in_celsius,
            water_temperature_from_heat_generator_in_celsius: values.water_temperature_from_heat_generator_in_celsius,
            mass_of_input_water_flows_from_heat_generator_in_kg: masses.from_heat_generator_in_kg,
            mass_of_input_water_flows_of_secondary_side_in_kg: masses.from_heat_distribution_system_in_kg,
            water_mass_in_storage_in_kg: self.water_mass_in_storage_in_kg,
            previous_mean_water_temperature_in_water_storage_in_celsius: values.start_temperature_in_celsius,
            water_temperature_from_secondary_heat_generator_in_celsius: values
                .water_temperature_from_secondary_heat_generator_in_celsius,
            mass_of_input_water_flows_from_secondary_heat_generator_in_kg: masses.from_secondary_heat_generator_in_kg,
        });
        // `self.mean_water_temperature_in_water_storage_in_celsius` is set by the mixing law, before the outlets.
        self.mean_water_temperature_in_water_storage_in_celsius = mean_temperature_in_celsius;
        let energies = self.stratification_energies(mean_temperature_in_celsius, &values, &masses);
        let outlets = self.stratified_outlets(&values)?;
        let powers = calculate_stratification_powers(&values);
        Ok(StratificationResults {
            values,
            energies,
            powers,
            outlets,
            standby_heat_loss_in_watt: self.state.current.heat_loss_in_watt,
        })
    }

    /// Read the mass-mixing path's inputs once, in the order Python reads them.
    fn stratification_inputs(&self, inputs: &[f64]) -> StratificationInputs {
        let (primary_temperature, primary_flow, secondary_temperature, secondary_flow) = match self.generator_inputs {
            Some(ports) => (
                ports.water_temperature_heat_generator_input.value(inputs),
                ports.water_mass_flow_rate_heat_generator_input.value(inputs),
                ports.water_temperature_secondary_heat_generator_input.value(inputs),
                ports.water_mass_flow_rate_secondary_heat_generator_input.value(inputs),
            ),
            // Python leaves all four at the int 0 when the buffer has no generator inputs.
            None => (0.0, 0.0, 0.0, 0.0),
        };
        StratificationInputs {
            state_controller: self.inputs.state.value(inputs),
            start_temperature_in_celsius: self.state.current.mean_water_temperature_in_celsius,
            water_temperature_from_heat_distribution_system_in_celsius: self
                .inputs
                .water_temperature_heat_distribution_system_input
                .value(inputs),
            water_mass_flow_rate_from_hds_in_kg_per_second: self
                .inputs
                .water_mass_flow_rate_heat_distribution_system_input
                .value(inputs),
            water_temperature_from_heat_generator_in_celsius: primary_temperature,
            water_mass_flow_rate_from_heat_generator_in_kg_per_second: primary_flow,
            water_temperature_from_secondary_heat_generator_in_celsius: secondary_temperature,
            water_mass_flow_rate_from_secondary_heat_generator_in_kg_per_second: secondary_flow,
        }
    }

    /// `calculate_thermal_energy_*`: the five energies of one mass-mixing step, in Wh.
    fn stratification_energies(
        &self,
        mean_temperature_in_celsius: f64,
        values: &StratificationInputs,
        masses: &StratificationMasses,
    ) -> StratificationEnergies {
        let previous =
            calculate_thermal_energy_in_storage(self.water_mass_in_storage_in_kg, values.start_temperature_in_celsius);
        let current =
            calculate_thermal_energy_in_storage(self.water_mass_in_storage_in_kg, mean_temperature_in_celsius);
        let increase = calculate_thermal_energy_increase_or_decrease_in_storage(current, previous);
        let start = values.start_temperature_in_celsius;
        StratificationEnergies {
            in_storage_in_watt_hour: current,
            increase_in_storage_in_watt_hour: increase,
            from_heat_generator_in_watt_hour: calculate_thermal_energy_of_water_flow(
                masses.from_heat_generator_in_kg,
                values.water_temperature_from_heat_generator_in_celsius - start,
            ),
            from_secondary_heat_generator_in_watt_hour: calculate_thermal_energy_of_water_flow(
                masses.from_secondary_heat_generator_in_kg,
                values.water_temperature_from_secondary_heat_generator_in_celsius - start,
            ),
            from_heat_distribution_in_watt_hour: calculate_thermal_energy_of_water_flow(
                masses.from_heat_distribution_system_in_kg,
                values.water_temperature_from_heat_distribution_system_in_celsius - start,
            ),
        }
    }

    /// The three outlets of the mass-mixing path, which depend on the controller state input.
    ///
    /// # Errors
    /// The `ValueError` "unknown storage controller state." where Python raises it for a state that is neither 1 nor 0.
    fn stratified_outlets(&self, values: &StratificationInputs) -> Result<StratifiedOutlets, Refusal> {
        let mean = values.start_temperature_in_celsius;
        let t_hds = values.water_temperature_from_heat_distribution_system_in_celsius;
        if self.heat_exchanger_is_present {
            return Ok(StratifiedOutlets {
                to_heat_distribution_in_celsius: mean,
                to_heat_generator_in_celsius: mean,
                to_secondary_heat_generator_in_celsius: mean,
            });
        }
        let from_hds = |water_input_temperature_in_celsius| {
            calculate_water_output_temperature(WaterOutputTemperatureRequest {
                mean_water_temperature_in_water_storage_in_celsius: mean,
                mixing_factor_water_input_portion: self.factor_for_water_input_portion,
                mixing_factor_water_storage_portion: self.factor_for_water_storage_portion,
                water_input_temperature_in_celsius,
            })
        };
        let to_heat_generator_in_celsius = from_hds(t_hds);
        let to_secondary_heat_generator_in_celsius = from_hds(t_hds);
        let to_heat_distribution_in_celsius = if values.state_controller == 1.0 {
            from_hds(values.water_temperature_from_heat_generator_in_celsius)
        } else if values.state_controller == 0.0 {
            mean
        } else {
            return Err(Refusal::value_error("unknown storage controller state."));
        };
        Ok(StratifiedOutlets {
            to_heat_distribution_in_celsius,
            to_heat_generator_in_celsius,
            to_secondary_heat_generator_in_celsius,
        })
    }

    /// The "Set outputs" block of `simulate_stratification_path`, before the state is advanced.
    fn publish_stratification_outputs(&self, inputs: &[f64], outputs: &mut Outputs, results: &StratificationResults) {
        let ports = self.outputs;
        if self.parallel {
            outputs.set(
                ports.water_temperature_heat_distribution_system_output,
                results.outlets.to_heat_distribution_in_celsius,
            );
        }
        outputs.set(ports.water_temperature_heat_generator_output, results.outlets.to_heat_generator_in_celsius);
        outputs.set(
            ports.water_temperature_secondary_heat_generator_output,
            results.outlets.to_secondary_heat_generator_in_celsius,
        );
        outputs.set(ports.water_temperature_mean, results.values.start_temperature_in_celsius);
        outputs.set(ports.thermal_energy_in_storage, results.energies.in_storage_in_watt_hour);
        outputs.set(ports.thermal_energy_from_heat_generator, results.energies.from_heat_generator_in_watt_hour);
        outputs.set(
            ports.thermal_energy_from_secondary_heat_generator,
            results.energies.from_secondary_heat_generator_in_watt_hour,
        );
        outputs.set(
            ports.thermal_energy_input_heat_distribution_system,
            results.energies.from_heat_distribution_in_watt_hour,
        );
        outputs.set(ports.thermal_energy_increase_in_storage, results.energies.increase_in_storage_in_watt_hour);
        self.publish_surroundings(inputs, outputs, results.standby_heat_loss_in_watt);
        outputs.set(ports.thermal_power_heat_distribution, results.powers.heat_distribution_in_watt);
        outputs.set(ports.thermal_power_from_heat_generator, results.powers.from_heat_generator_in_watt);
        outputs.set(
            ports.thermal_power_from_secondary_heat_generator,
            results.powers.from_secondary_heat_generator_in_watt,
        );
    }

    /// The "Set state" block of `simulate_stratification_path`: subtract the standby loss and publish the end
    /// temperatures from the new state's mean temperature.
    fn finish_stratification_state(&mut self, inputs: &[f64], outputs: &mut Outputs, results: &StratificationResults) {
        let (heat_loss_in_watt, temperature_loss_in_kelvin_per_second) =
            calculate_heat_loss_and_temperature_loss(HeatLossRequest {
                storage_surface_in_m2: self.storage_surface_in_m2,
                mean_water_temperature_in_water_storage_in_celsius: self
                    .mean_water_temperature_in_water_storage_in_celsius,
                heat_transfer_coefficient_in_watt_per_m2_per_kelvin: self
                    .heat_transfer_coefficient_in_watt_per_m2_per_kelvin,
                mass_in_storage_in_kg: self.water_mass_in_storage_in_kg,
                ambient_temperature_in_celsius: self.surrounding_temperature.value(inputs),
            });
        self.state.current.heat_loss_in_watt = heat_loss_in_watt;
        self.state.current.temperature_loss_in_celsius_per_timestep =
            temperature_loss_in_kelvin_per_second * self.seconds_per_timestep;
        self.state.current.mean_water_temperature_in_celsius = self.mean_water_temperature_in_water_storage_in_celsius
            - self.state.current.temperature_loss_in_celsius_per_timestep;
        let mean = self.state.current.mean_water_temperature_in_celsius;
        outputs.set(self.outputs.water_temperature_at_start_of_step, results.values.start_temperature_in_celsius);
        outputs.set(self.outputs.water_temperature_at_end_of_step, mean);
        for port in self.end_of_step_without_circuit_outputs.as_array() {
            outputs.set(port, mean);
        }
    }
}

/// `SimpleHotWaterStorage.start_of_step_node_step`: book the circuits and the loss on `T0`, in J and °C.
///
/// The heats are summed with Python's `math.fsum` in the order of the inflows, then `-loss` and `-drawn`; a circuit
/// with a negative mass flow is refused by `hydronics.circuit_power_w`.
///
/// # Errors
/// A `NegativeMassFlowError` refusal for a negative inflow, or an `OverflowError` or `ValueError` from `math.fsum`.
pub fn start_of_step_node_step(request: &StartOfStepNodeRequest) -> Result<StartOfStepNodeStep, Refusal> {
    let mut heat_in = [0.0; NUMBER_OF_CIRCUITS];
    for (heat, inflow) in heat_in.iter_mut().zip(request.inflows) {
        *heat =
            hydronics::circuit_power_w(inflow.mass_flow_kg_per_s, inflow.temperature_c, request.t0_c)? * request.dt_s;
    }
    let loss = request.ua_w_per_k * (request.t0_c - request.t_amb_c) * request.dt_s;
    let drawn = request.heat_drawn_w * request.dt_s;
    let sum = fsum(&[heat_in[0], heat_in[1], heat_in[2], -loss, -drawn])?;
    let t_end = request.t0_c + sum / request.heat_capacity_j_per_k;
    Ok(StartOfStepNodeStep { t_end_c: t_end, heat_in_j_per_inflow: heat_in, loss_j: loss, heat_drawn_j: drawn })
}

/// `SimpleWaterStorage.calculate_masses_of_water_flows` twice, as the mass-mixing path calls it: once for the
/// primary generator and the distribution, once for the secondary generator (whose distribution mass it discards).
fn calculate_water_masses(seconds_per_timestep: f64, values: &StratificationInputs) -> StratificationMasses {
    let (from_heat_generator_in_kg, from_heat_distribution_system_in_kg) =
        calculate_masses_of_water_flows(WaterMassFlowsRequest {
            water_mass_flow_rate_from_heat_generator_in_kg_per_second: values
                .water_mass_flow_rate_from_heat_generator_in_kg_per_second,
            water_mass_flow_rate_of_secondary_side_in_kg_per_second: values
                .water_mass_flow_rate_from_hds_in_kg_per_second,
            seconds_per_timestep,
        });
    let (from_secondary_heat_generator_in_kg, _) = calculate_masses_of_water_flows(WaterMassFlowsRequest {
        water_mass_flow_rate_from_heat_generator_in_kg_per_second: values
            .water_mass_flow_rate_from_secondary_heat_generator_in_kg_per_second,
        water_mass_flow_rate_of_secondary_side_in_kg_per_second: values.water_mass_flow_rate_from_hds_in_kg_per_second,
        seconds_per_timestep,
    });
    StratificationMasses {
        from_heat_generator_in_kg,
        from_secondary_heat_generator_in_kg,
        from_heat_distribution_system_in_kg,
    }
}

/// `SimpleWaterStorage.calculate_masses_of_water_flows`: the masses of two flows over one step, in kg.
fn calculate_masses_of_water_flows(request: WaterMassFlowsRequest) -> (f64, f64) {
    (
        request.water_mass_flow_rate_from_heat_generator_in_kg_per_second * request.seconds_per_timestep,
        request.water_mass_flow_rate_of_secondary_side_in_kg_per_second * request.seconds_per_timestep,
    )
}

/// `SimpleWaterStorage.calculate_mean_water_temperature_in_water_storage`: mix all input water by mass, in °C.
fn calculate_mean_water_temperature_in_water_storage(request: MeanTemperatureRequest) -> f64 {
    (request.water_mass_in_storage_in_kg * request.previous_mean_water_temperature_in_water_storage_in_celsius
        + request.mass_of_input_water_flows_from_heat_generator_in_kg
            * request.water_temperature_from_heat_generator_in_celsius
        + request.mass_of_input_water_flows_from_secondary_heat_generator_in_kg
            * request.water_temperature_from_secondary_heat_generator_in_celsius
        + request.mass_of_input_water_flows_of_secondary_side_in_kg
            * request.water_temperature_input_of_secondary_side_in_celsius)
        / (request.water_mass_in_storage_in_kg
            + request.mass_of_input_water_flows_from_heat_generator_in_kg
            + request.mass_of_input_water_flows_from_secondary_heat_generator_in_kg
            + request.mass_of_input_water_flows_of_secondary_side_in_kg)
}

/// `SimpleWaterStorage.calculate_thermal_energy_in_storage`: the heat held relative to 0 °C, in Wh.
fn calculate_thermal_energy_in_storage(mass_in_storage_in_kg: f64, mean_temperature_in_celsius: f64) -> f64 {
    hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K * mass_in_storage_in_kg * mean_temperature_in_celsius
        / hydronics::JOULES_PER_WATT_HOUR
}

/// `SimpleWaterStorage.calculate_thermal_energy_of_water_flow`: the heat of a water mass at a lift, in Wh.
fn calculate_thermal_energy_of_water_flow(water_mass_in_kg: f64, temperature_difference_in_kelvin: f64) -> f64 {
    (1.0 / hydronics::JOULES_PER_WATT_HOUR)
        * hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K
        * water_mass_in_kg
        * temperature_difference_in_kelvin
}

/// `SimpleWaterStorage.calculate_thermal_energy_increase_or_decrease_in_storage`: the change of heat held, in Wh.
fn calculate_thermal_energy_increase_or_decrease_in_storage(
    current_in_watt_hour: f64,
    previous_in_watt_hour: f64,
) -> f64 {
    current_in_watt_hour - previous_in_watt_hour
}

/// `SimpleWaterStorage.calculate_water_output_temperature`: the blend of incoming and stored water, in °C.
fn calculate_water_output_temperature(request: WaterOutputTemperatureRequest) -> f64 {
    request.mixing_factor_water_input_portion * request.water_input_temperature_in_celsius
        + request.mixing_factor_water_storage_portion * request.mean_water_temperature_in_water_storage_in_celsius
}

/// `SimpleWaterStorage.calculate_thermal_power_of_water_flow`: a circuit's power from its lift, in W.
fn calculate_thermal_power_of_water_flow(request: ThermalPowerRequest) -> f64 {
    hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K
        * request.water_mass_flow_in_kg_per_s
        * (request.water_temperature_hot_in_celsius - request.water_temperature_cold_in_celsius)
}

/// `SimpleWaterStorage.calculate_thermal_power_of_water_flow` for the three circuits of the mass-mixing path.
fn calculate_stratification_powers(values: &StratificationInputs) -> StratificationPowers {
    let start = values.start_temperature_in_celsius;
    StratificationPowers {
        from_heat_generator_in_watt: calculate_thermal_power_of_water_flow(ThermalPowerRequest {
            water_mass_flow_in_kg_per_s: values.water_mass_flow_rate_from_heat_generator_in_kg_per_second,
            water_temperature_cold_in_celsius: start,
            water_temperature_hot_in_celsius: values.water_temperature_from_heat_generator_in_celsius,
        }),
        heat_distribution_in_watt: calculate_thermal_power_of_water_flow(ThermalPowerRequest {
            water_mass_flow_in_kg_per_s: values.water_mass_flow_rate_from_hds_in_kg_per_second,
            water_temperature_cold_in_celsius: values.water_temperature_from_heat_distribution_system_in_celsius,
            water_temperature_hot_in_celsius: start,
        }),
        from_secondary_heat_generator_in_watt: calculate_thermal_power_of_water_flow(ThermalPowerRequest {
            water_mass_flow_in_kg_per_s: values.water_mass_flow_rate_from_secondary_heat_generator_in_kg_per_second,
            water_temperature_cold_in_celsius: start,
            water_temperature_hot_in_celsius: values.water_temperature_from_secondary_heat_generator_in_celsius,
        }),
    }
}

/// `SimpleWaterStorage.calculate_heat_loss_and_temperature_loss`: the standby loss, in W, and its temperature
/// loss per second, in K/s, of the buffer's mixed mean temperature.
fn calculate_heat_loss_and_temperature_loss(request: HeatLossRequest) -> (f64, f64) {
    let heat_loss_in_watt = calculate_heat_loss_in_watt(&request);
    let temperature_loss_in_kelvin_per_second =
        heat_loss_in_watt / (hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K * request.mass_in_storage_in_kg);
    (heat_loss_in_watt, temperature_loss_in_kelvin_per_second)
}

/// `SimpleWaterStorage.calculate_heat_loss_in_watt`: `h A (T_mean - T_ambient)`, in W.
fn calculate_heat_loss_in_watt(request: &HeatLossRequest) -> f64 {
    request.heat_transfer_coefficient_in_watt_per_m2_per_kelvin
        * request.storage_surface_in_m2
        * (request.mean_water_temperature_in_water_storage_in_celsius - request.ambient_temperature_in_celsius)
}

#[cfg(test)]
mod tests {
    use super::*;
    use hisim_component::numbers::fsum;
    use hisim_component::{Component, Handover, Outputs, Step};
    use hisim_hydronics::engine as hydronics;
    use serde_json::{json, Value};

    use crate::ports::{
        INDOOR_AIR_TEMPERATURE_IN_CELSIUS, OUTSIDE_AIR_TEMPERATURE_IN_CELSIUS, UNHEATED_CELLAR_TEMPERATURE_IN_CELSIUS,
    };

    /// A whole hand-over in `/task/handover_example.json`'s shape, with a round 250 l vessel: configuration,
    /// simulation parameters and ports, no internals.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// The example's configured vessel volume, in l.
    const EXAMPLE_VOLUME_IN_LITER: f64 = 250.0;

    /// The example's configured heat transfer coefficient, in W/(m² K).
    const EXAMPLE_HEAT_TRANSFER_COEFFICIENT: f64 = 2.0;

    /// The example hand-over's three surrounding temperatures, in °C.
    const INDOOR_AIR_IN_CELSIUS: f64 = 20.0;
    const CELLAR_AIR_IN_CELSIUS: f64 = 12.0;
    const OUTSIDE_AIR_IN_CELSIUS: f64 = 5.0;

    /// `M = rho V = 0.992 kg/l × 250 l = 248 kg`, and `C = M c = 248 kg × 4180 J/(kg K) = 1 036 640 J/K`.
    const EXAMPLE_WATER_MASS_IN_KG: f64 = hydronics::WATER_DENSITY_KG_PER_LITER * EXAMPLE_VOLUME_IN_LITER;
    const EXAMPLE_HEAT_CAPACITY_IN_J_PER_K: f64 = EXAMPLE_WATER_MASS_IN_KG * hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K;

    /// The example hand-over's ten inputs, in its `input_names` order: distribution return and flow, primary
    /// supply and flow, secondary supply and flow, controller state, indoor, cellar and outside temperature.
    const EXAMPLE_INPUTS: [f64; 10] =
        [31.0, 0.5, 45.0, 0.3, 60.0, 0.1, 1.0, INDOOR_AIR_IN_CELSIUS, CELLAR_AIR_IN_CELSIUS, OUTSIDE_AIR_IN_CELSIUS];

    /// The six inputs of a series buffer, in `make_series`'s order.
    const SERIES_INPUTS: [f64; 6] =
        [31.0, 0.5, 0.0, INDOOR_AIR_IN_CELSIUS, CELLAR_AIR_IN_CELSIUS, OUTSIDE_AIR_IN_CELSIUS];

    /// The number of outputs the example hand-over declares.
    const NUMBER_OF_OUTPUTS: usize = 23;

    /// Parse and build a twin from a hand-over's JSON text.
    fn twin_from(json_text: &str) -> (Handover, HotWaterStorageTwin) {
        let handover = Handover::parse(json_text).expect("a readable hand-over");
        let twin = HotWaterStorageTwin::from_handover(&handover).expect("a buildable hand-over");
        (handover, twin)
    }

    /// The example hand-over as a JSON value with some of its values changed.
    fn edited(edits: impl FnOnce(&mut Value)) -> Value {
        let mut value: Value = serde_json::from_str(EXAMPLE).expect("the example is JSON");
        edits(&mut value);
        value
    }

    /// Build a twin from the example hand-over with some of its values changed.
    fn twin_edited(edits: impl FnOnce(&mut Value)) -> (Handover, HotWaterStorageTwin) {
        twin_from(&edited(edits).to_string())
    }

    /// The refusal of a configuration edited from the example hand-over.
    fn refusal_edited(edits: impl FnOnce(&mut Value)) -> Refusal {
        let handover = Handover::parse(&edited(edits).to_string()).expect("a readable hand-over");
        HotWaterStorageTwin::from_handover(&handover).expect_err("a refused configuration")
    }

    /// Set the run's step length in the hand-over and in its simulation parameters.
    fn set_seconds(value: &mut Value, seconds: i64) {
        value["seconds_per_timestep"] = json!(seconds);
        value["simulation_parameters"]["seconds_per_timestep"] = json!(seconds);
    }

    /// Make the hand-over describe a buffer in series with its heat source: six inputs, no generator inputs.
    fn make_series(value: &mut Value) {
        value["config"]["position_hot_water_storage_in_system"] =
            json!(PositionHotWaterStorageInSystemSetup::SeriesToHeatSource.name());
        value["input_names"] = json!([
            "WaterTemperatureFromHeatDistribution",
            "WaterMassFlowRateFromHeatDistributionSystem",
            "State",
            "IndoorAirTemperatureInCelsius",
            "UnheatedCellarTemperatureInCelsius",
            "OutsideAirTemperatureInCelsius"
        ]);
        value["connected_inputs"] = json!([true, true, false, true, true, true]);
    }

    /// The position of a named input in a hand-over's input list.
    fn input_index(handover: &Handover, name: &str) -> usize {
        handover.input_names.iter().position(|candidate| candidate == name).expect("declared")
    }

    /// The example inputs with named values changed.
    fn example_inputs(handover: &Handover, changes: &[(&str, f64)]) -> Vec<f64> {
        let mut inputs = EXAMPLE_INPUTS.to_vec();
        for (name, value) in changes {
            inputs[input_index(handover, name)] = *value;
        }
        inputs
    }

    /// The value an output of one call holds, by its Python name.
    fn output(handover: &Handover, outputs: &Outputs, name: &str) -> f64 {
        let index = handover.output_names.iter().position(|candidate| candidate == name).expect("declared");
        outputs.values()[index].expect("the step sets it")
    }

    /// One call of the twin on the given inputs.
    fn simulate(twin: &mut HotWaterStorageTwin, inputs: &[f64]) -> Outputs {
        let mut outputs = Outputs::new(NUMBER_OF_OUTPUTS);
        twin.simulate(Step { timestep: 0, force_convergence: false }, inputs, &mut outputs).expect("a step");
        outputs
    }

    /// The standby loss a start-of-step node books: `UA (T0 - T_amb) dt` joules, published divided by `dt`.
    fn node_loss_in_watt(twin: &HotWaterStorageTwin, start_in_celsius: f64, ambient_in_celsius: f64) -> f64 {
        let dt = twin.seconds_per_timestep;
        let loss_in_joule =
            twin.heat_loss_coefficient_in_watt_per_kelvin * (start_in_celsius - ambient_in_celsius) * dt;
        loss_in_joule / dt
    }

    /// A one-second node of 1 kg of water at 40 °C with one inflow and no standby loss, for the edge tests.
    fn one_inflow_request(mass_flow_kg_per_s: f64, temperature_c: f64) -> StartOfStepNodeRequest {
        StartOfStepNodeRequest {
            t0_c: 40.0,
            inflows: [Inflow { mass_flow_kg_per_s, temperature_c }, Inflow::none(), Inflow::none()],
            ua_w_per_k: 0.0,
            t_amb_c: 40.0,
            dt_s: 1.0,
            heat_capacity_j_per_k: hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K,
            heat_drawn_w: 0.0,
        }
    }

    /// Two finite floats agree to the harness's relative tolerance; the harness compares a law's exact bits.
    fn assert_close(got: f64, expected: f64, label: &str) {
        let tolerance = 1e-9 * expected.abs().max(1.0);
        assert!((got - expected).abs() <= tolerance, "{label}: {got} against {expected}");
    }

    /// A constructor that reads an internal instead of deriving `M`, `C` or `UA`, or picks the wrong model or
    /// location, sends every 900 s output to the wrong value.
    #[test]
    fn a_900_s_buffer_derives_mass_capacity_and_loss_from_its_configuration() {
        let (_, twin) = twin_from(EXAMPLE);
        assert_eq!(twin.seconds_per_timestep, 900.0);
        assert_eq!(twin.water_mass_in_storage_in_kg, EXAMPLE_WATER_MASS_IN_KG);
        assert_eq!(twin.water_mass_in_storage_in_kg, 248.0);
        assert_eq!(twin.heat_capacity_in_joule_per_kelvin, EXAMPLE_HEAT_CAPACITY_IN_J_PER_K);
        assert_eq!(twin.heat_capacity_in_joule_per_kelvin, 1_036_640.0);
        assert_eq!(twin.heat_transfer_coefficient_in_watt_per_m2_per_kelvin, EXAMPLE_HEAT_TRANSFER_COEFFICIENT);
        assert_eq!(twin.storage_surface_in_m2, calculate_surface_area_of_storage(EXAMPLE_VOLUME_IN_LITER));
        assert_eq!(
            twin.heat_loss_coefficient_in_watt_per_kelvin,
            EXAMPLE_HEAT_TRANSFER_COEFFICIENT * twin.storage_surface_in_m2
        );
        assert_eq!(twin.factor_for_water_storage_portion, 1.0);
        assert_eq!(twin.factor_for_water_input_portion, 0.0);
        assert!(twin.heat_exchanger_is_present);
        assert!(twin.runs_start_of_step_node);
        assert!(twin.parallel);
        assert!(!twin.releases_into_heated_zone);
        assert_eq!(twin.surrounding_temperature.name, UNHEATED_CELLAR_TEMPERATURE_IN_CELSIUS);
        assert_eq!(twin.mean_water_temperature_in_water_storage_in_celsius, INITIAL_TEMPERATURE_IN_CELSIUS);
        assert_eq!(twin.state.current.mean_water_temperature_in_celsius, INITIAL_TEMPERATURE_IN_CELSIUS);
        assert_eq!(twin.state.current.temperature_loss_in_celsius_per_timestep, 0.0);
        assert_eq!(twin.state.current.heat_loss_in_watt, 0.0);
        assert_eq!(twin.state.current, twin.state.saved);
    }

    /// A step whose mixing factors ignore its length, or a series buffer that reads generator inputs, sends the
    /// mass-mixing outlets to the wrong temperature and reads a circuit that is not wired.
    #[test]
    fn a_60_s_series_buffer_without_a_heat_exchanger_keeps_a_sixtieth_of_the_stored_water() {
        let (_, twin) = twin_edited(|value| {
            make_series(value);
            set_seconds(value, 60);
            value["config"]["heat_exchanger_is_present"] = json!(false);
            value["config"]["installation_location"] = json!("heated_zone");
        });
        let stored = 60.0 / SECONDS_PER_HOUR;
        assert_eq!(twin.seconds_per_timestep, 60.0);
        assert_eq!(twin.water_mass_in_storage_in_kg, EXAMPLE_WATER_MASS_IN_KG);
        assert_eq!(twin.heat_capacity_in_joule_per_kelvin, EXAMPLE_HEAT_CAPACITY_IN_J_PER_K);
        assert_eq!(twin.storage_surface_in_m2, calculate_surface_area_of_storage(EXAMPLE_VOLUME_IN_LITER));
        assert_eq!(twin.heat_loss_coefficient_in_watt_per_kelvin, 2.0 * twin.storage_surface_in_m2);
        // A 60 s step keeps 60/3600 = 1/60 of the stored water and blends in the other 59/60.
        assert_eq!(twin.factor_for_water_storage_portion, stored);
        assert_eq!(twin.factor_for_water_input_portion, 1.0 - stored);
        assert_eq!(stored + (1.0 - stored), 1.0);
        assert!(!twin.heat_exchanger_is_present);
        assert!(!twin.runs_start_of_step_node);
        assert!(!twin.parallel);
        assert!(twin.releases_into_heated_zone);
        assert_eq!(twin.surrounding_temperature.name, INDOOR_AIR_TEMPERATURE_IN_CELSIUS);
        assert!(twin.generator_inputs.is_none());
    }

    /// A long step that still blends incoming water, or an outdoor tank that reads the cellar, gives the wrong
    /// outlet and the wrong standby loss.
    #[test]
    fn an_hour_or_longer_step_keeps_all_the_stored_water() {
        let (_, twin) = twin_edited(|value| {
            set_seconds(value, 3600);
            value["config"]["volume_heating_water_storage_in_liter"] = json!(1500.0);
            value["config"]["heat_transfer_coefficient_in_watt_per_m2_per_kelvin"] = json!(1.5);
            value["config"]["heat_exchanger_is_present"] = json!(false);
            value["config"]["installation_location"] = json!("outdoors");
        });
        assert_eq!(twin.water_mass_in_storage_in_kg, 1500.0 * hydronics::WATER_DENSITY_KG_PER_LITER);
        assert_eq!(twin.water_mass_in_storage_in_kg, 1488.0);
        assert_eq!(twin.heat_capacity_in_joule_per_kelvin, 1488.0 * hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K);
        assert_eq!(twin.heat_capacity_in_joule_per_kelvin, 6_219_840.0);
        assert_eq!(twin.storage_surface_in_m2, calculate_surface_area_of_storage(1500.0));
        assert_eq!(twin.heat_loss_coefficient_in_watt_per_kelvin, 1.5 * twin.storage_surface_in_m2);
        // At 3600 s the first branch reaches 3600/3600 = 1; beyond it the long-step branch states (1, 0).
        assert_eq!(twin.factor_for_water_storage_portion, 1.0);
        assert_eq!(twin.factor_for_water_input_portion, 0.0);
        assert!(twin.runs_start_of_step_node);
        assert!(!twin.releases_into_heated_zone);
        assert_eq!(twin.surrounding_temperature.name, OUTSIDE_AIR_TEMPERATURE_IN_CELSIUS);
    }

    /// A NaN that slips into the first branch, a `-0.0` that loses its sign, or an infinite step taking the refusal
    /// branch gives mixing factors Python never computes.
    #[test]
    fn the_mixing_factor_edges_follow_python_branches() {
        assert_eq!(calculate_mixing_factor_for_water_temperature_outputs(0.0).expect("zero is in range"), (0.0, 1.0));
        let (negative_zero, incoming) =
            calculate_mixing_factor_for_water_temperature_outputs(-0.0).expect("-0.0 is in range");
        assert_eq!(negative_zero.to_bits(), (-0.0f64).to_bits());
        assert_eq!(incoming, 1.0);
        // The smallest subnormal is in [0, 3600] but dividing it by 3600 underflows to +0.0.
        let subnormal = f64::from_bits(1);
        assert!(subnormal > 0.0 && subnormal < f64::MIN_POSITIVE);
        assert_eq!(
            calculate_mixing_factor_for_water_temperature_outputs(subnormal).expect("subnormal is in range"),
            (0.0, 1.0)
        );
        for seconds in [SECONDS_PER_HOUR, 3601.0, f64::INFINITY] {
            assert_eq!(
                calculate_mixing_factor_for_water_temperature_outputs(seconds).expect("a long step"),
                (1.0, 0.0),
                "{seconds}"
            );
        }
        for seconds in [f64::NAN, f64::NEG_INFINITY, -1.0] {
            let refusal = calculate_mixing_factor_for_water_temperature_outputs(seconds)
                .expect_err("Python's else branch refuses it");
            assert_eq!(refusal.class_name, "ValueError", "{seconds}");
            assert_eq!(refusal.message, "unknown value for seconds per timestep");
            assert_eq!(refusal.python_message(), "ValueError: unknown value for seconds per timestep");
        }
    }

    /// A surface that omits the lids or scales with the volume instead of the radius squared gives every standby
    /// loss the wrong coefficient; the harness compares `powf`'s exact bits.
    #[test]
    fn the_cylinder_surface_obeys_cylinder_geometry() {
        // V = 4 pi r³: this volume gives r = 1 m. A = 2 pi r (4r) + 2 pi r² = 10 pi m².
        let one_meter_radius_volume_in_liter = HEIGHT_IN_RADII * PI / CUBIC_METERS_PER_LITER;
        let area = calculate_surface_area_of_storage(one_meter_radius_volume_in_liter);
        assert_close(area, 10.0 * PI, "a cylinder of radius 1 m");
        // Eight times the volume doubles the radius and quadruples the surface.
        let small = calculate_surface_area_of_storage(250.0);
        assert_close(calculate_surface_area_of_storage(8.0 * 250.0), 4.0 * small, "eight times the volume");
    }

    /// A whole component needs the run's simulation parameters: the model switch and the safety check read them.
    #[test]
    fn a_handover_without_simulation_parameters_is_refused() {
        let refusal = refusal_edited(|value| {
            value.as_object_mut().expect("a hand-over object").remove("simulation_parameters");
        });
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("simulation_parameters"), "{refusal}");
        assert!(refusal.python_message().starts_with("ValueError: "), "{refusal}");
    }

    /// `check_mixed_node_step_is_safe`: a 900 s step at or below the threshold would iterate a mixed node.
    #[test]
    fn a_mixed_node_over_a_step_above_600_s_is_refused() {
        let refusal = refusal_edited(|value| {
            set_seconds(value, 900);
            value["simulation_parameters"]["part_load_above_seconds"] = json!(900.0);
        });
        assert_eq!(refusal.class_name, "MixedNodeStepTooLongError");
        assert!(refusal.message.contains("900 s steps"), "{refusal}");
        assert!(refusal.message.contains("part_load_above_seconds = 900 s"), "{refusal}");
        assert!(refusal.message.contains("Lower part_load_above_seconds below 900 s"), "{refusal}");
        assert!(refusal.message.contains("at most 600 s"), "{refusal}");

        // The same step with the default threshold is a start-of-step node; 600 s is safe at any threshold.
        let (_, twin) = twin_from(EXAMPLE);
        assert!(twin.runs_start_of_step_node);
        let (_, short) = twin_edited(|value| {
            set_seconds(value, 600);
            value["simulation_parameters"]["part_load_above_seconds"] = json!(600.0);
        });
        assert!(!short.runs_start_of_step_node);
        // The safety check belongs to the node model: a stratified buffer has no mixed node to overcharge.
        let (_, stratified) = twin_edited(|value| {
            set_seconds(value, 900);
            value["config"]["heat_exchanger_is_present"] = json!(false);
            value["simulation_parameters"]["part_load_above_seconds"] = json!(900.0);
        });
        assert!(!stratified.heat_exchanger_is_present);
        assert!(!stratified.runs_start_of_step_node);
    }

    /// `MixedNode.check_constants`: the buffer refuses a negative loss coefficient at construction.
    #[test]
    fn a_negative_loss_coefficient_is_refused() {
        let refusal = refusal_edited(|value| {
            value["config"]["heat_transfer_coefficient_in_watt_per_m2_per_kelvin"] = json!(-2.0);
        });
        assert_eq!(refusal.class_name, "NegativeHeatLossCoefficientError");
        assert!(refusal.message.contains("ua_w_per_k must be >= 0 W/K"), "{refusal}");
        assert!(refusal.python_message().starts_with("NegativeHeatLossCoefficientError: "), "{refusal}");
    }

    /// `MixedNode.check_constants`: a vessel without water has no heat capacity, and a NaN volume fails the loss
    /// coefficient's comparison first.
    #[test]
    fn a_vessel_without_water_is_refused() {
        let refusal = refusal_edited(|value| {
            value["config"]["volume_heating_water_storage_in_liter"] = json!(0.0);
        });
        assert_eq!(refusal.class_name, "NonPositiveHeatCapacityError");
        assert!(refusal.message.contains("heat_capacity_j_per_k must be > 0 J/K"), "{refusal}");
        let refusal = refusal_edited(|value| {
            value["config"]["volume_heating_water_storage_in_liter"] = json!(null);
        });
        assert_eq!(refusal.class_name, "NegativeHeatLossCoefficientError");
        assert!(refusal.message.contains("ua_w_per_k must be >= 0 W/K"), "{refusal}");
        assert!(refusal.message.contains("nan"), "{refusal}");
    }

    /// `MixedNode.check_constants`: a non-positive step length cannot be integrated, even with a good vessel.
    #[test]
    fn a_non_positive_step_length_is_refused_by_the_node_constants() {
        for seconds in [0, -60] {
            let refusal = refusal_edited(|value| {
                set_seconds(value, seconds);
            });
            assert_eq!(refusal.class_name, "NonPositiveTimestepError", "{seconds}");
            assert!(refusal.message.contains("dt_s must be > 0 s"), "{refusal}");
            assert!(refusal.message.contains(&format!("got {seconds}.0")), "{refusal}");
        }
    }

    /// Without a heat exchanger a negative step reaches Python's mixing-factor branch instead.
    #[test]
    fn a_negative_step_without_a_heat_exchanger_is_refused_by_the_mixing_factors() {
        let refusal = refusal_edited(|value| {
            set_seconds(value, -60);
            value["config"]["heat_exchanger_is_present"] = json!(false);
        });
        assert_eq!(refusal.class_name, "ValueError");
        assert_eq!(refusal.message, "unknown value for seconds per timestep");
        assert_eq!(refusal.python_message(), "ValueError: unknown value for seconds per timestep");
    }

    /// `i_prepare_simulation`: exactly one wired input of the secondary charging circuit is refused, with the
    /// names a caller needs to wire the other one.
    #[test]
    fn a_secondary_coil_wired_by_half_is_refused_from_either_side() {
        for index in [4usize, 5usize] {
            let refusal = refusal_edited(|value| {
                value["connected_inputs"][index] = json!(true);
            });
            assert_eq!(refusal.class_name, "CoilWiredByHalfError", "index {index}");
            let wired = if index == 4 {
                "WaterTemperatureFromSecondaryHeatGenerator"
            } else {
                "WaterMassFlowRateFromSecondaryHeatGenerator"
            };
            let unwired = if index == 4 {
                "WaterMassFlowRateFromSecondaryHeatGenerator"
            } else {
                "WaterTemperatureFromSecondaryHeatGenerator"
            };
            assert!(
                refusal.message.contains(&format!("'{wired}' wired but its input '{unwired}' not wired")),
                "{refusal}"
            );
            assert!(refusal.message.contains("or wire neither"), "{refusal}");
        }
        // Both wired is a circuit, and neither wired is no circuit.
        let (_, both) = twin_edited(|value| {
            value["connected_inputs"][4] = json!(true);
            value["connected_inputs"][5] = json!(true);
        });
        assert!(both.generator_inputs.is_some());
        assert!(twin_from(EXAMPLE).1.generator_inputs.is_some());
    }

    /// The state's initial int 0 is declared a float in Python, so a snapshot reporting an int would change the
    /// state kind the simulator restores.
    #[test]
    fn the_initial_int_state_value_is_reported_as_a_float() {
        let (_, twin) = twin_from(EXAMPLE);
        let state = twin.get_state();
        let path = "state.temperature_loss_in_celsius_per_timestep";
        assert_eq!(state.iter().find(|(key, _)| key == path).map(|(_, value)| value), Some(&StateValue::Float(0.0)));
        assert_eq!(
            state.iter().find(|(key, _)| key == MEAN_WATER_TEMPERATURE_PATH).map(|(_, value)| value),
            Some(&StateValue::Float(INITIAL_TEMPERATURE_IN_CELSIUS))
        );
        assert_eq!(state.len(), 2 * SimpleWaterStorageState::FIELDS.len() + 1);
    }

    /// `set_state` of an int into a float field keeps the field a float, and save/restore copies the pair.
    #[test]
    fn set_state_and_the_memento_keep_python_kinds() {
        let (_, mut twin) = twin_from(EXAMPLE);
        twin.set_state("state.temperature_loss_in_celsius_per_timestep", &StateValue::Int(2)).expect("fits");
        twin.set_state(MEAN_WATER_TEMPERATURE_PATH, &StateValue::Float(41.5)).expect("fits");
        twin.state.current.mean_water_temperature_in_celsius = 50.0;
        twin.save_state();
        twin.state.current.mean_water_temperature_in_celsius = 60.0;
        twin.restore_state();
        let state = twin.get_state();
        assert_eq!(
            state.iter().find(|(key, _)| key == "state.temperature_loss_in_celsius_per_timestep").map(|(_, v)| v),
            Some(&StateValue::Float(2.0))
        );
        assert_eq!(
            state.iter().find(|(key, _)| key == "state.mean_water_temperature_in_celsius").map(|(_, v)| v),
            Some(&StateValue::Float(50.0))
        );
        assert_eq!(
            state.iter().find(|(key, _)| key == "previous_state.mean_water_temperature_in_celsius").map(|(_, v)| v),
            Some(&StateValue::Float(50.0))
        );
        assert_eq!(twin.mean_water_temperature_in_water_storage_in_celsius, 41.5);
    }

    /// An unknown controller state, including a NaN that fails both comparisons, must raise Python's ValueError
    /// with the message a caller reads, in the same place.
    #[test]
    fn an_unknown_controller_state_refuses_as_a_value_error() {
        for state in [2.0, f64::NAN] {
            let (handover, mut twin) = twin_edited(|value| {
                value["config"]["heat_exchanger_is_present"] = json!(false);
            });
            assert!(!twin.heat_exchanger_is_present);
            let inputs = example_inputs(&handover, &[("State", state)]);
            let mut outputs = Outputs::new(handover.output_names.len());
            let refusal = twin
                .simulate(Step { timestep: 0, force_convergence: false }, &inputs, &mut outputs)
                .expect_err("the state is neither 1 nor 0");
            assert_eq!(refusal.class_name, "ValueError");
            assert_eq!(refusal.message, "unknown storage controller state.");
            assert_eq!(refusal.python_message(), "ValueError: unknown storage controller state.");
        }
    }

    /// A mass that ignores the step length or swaps the two flows would mix the wrong amounts of water.
    #[test]
    fn water_masses_are_the_flow_times_the_step_length() {
        let request = WaterMassFlowsRequest {
            water_mass_flow_rate_from_heat_generator_in_kg_per_second: 0.3,
            water_mass_flow_rate_of_secondary_side_in_kg_per_second: 0.5,
            seconds_per_timestep: 60.0,
        };
        // 0.3 kg/s × 60 s = 18 kg and 0.5 kg/s × 60 s = 30 kg.
        assert_eq!(calculate_masses_of_water_flows(request), (18.0, 30.0));
        assert_eq!(
            calculate_masses_of_water_flows(WaterMassFlowsRequest { seconds_per_timestep: 900.0, ..request }),
            (270.0, 450.0)
        );
        assert_eq!(
            calculate_masses_of_water_flows(WaterMassFlowsRequest {
                water_mass_flow_rate_from_heat_generator_in_kg_per_second: 0.0,
                water_mass_flow_rate_of_secondary_side_in_kg_per_second: 0.0,
                ..request
            }),
            (0.0, 0.0)
        );
    }

    /// A mean that drops an inflow or divides by the wrong total mass sends every mass-mixing outlet to the wrong
    /// temperature.
    #[test]
    fn the_mixed_mean_is_the_mass_weighted_mean() {
        let request = MeanTemperatureRequest {
            water_temperature_input_of_secondary_side_in_celsius: 0.0,
            water_temperature_from_heat_generator_in_celsius: 60.0,
            mass_of_input_water_flows_from_heat_generator_in_kg: 100.0,
            mass_of_input_water_flows_of_secondary_side_in_kg: 0.0,
            water_mass_in_storage_in_kg: 100.0,
            previous_mean_water_temperature_in_water_storage_in_celsius: 40.0,
            water_temperature_from_secondary_heat_generator_in_celsius: 0.0,
            mass_of_input_water_flows_from_secondary_heat_generator_in_kg: 0.0,
        };
        // (100 kg × 40 °C + 100 kg × 60 °C) / 200 kg = 50 °C; with no inflow the store stays at 40 °C.
        assert_eq!(calculate_mean_water_temperature_in_water_storage(request), 50.0);
        let idle = MeanTemperatureRequest { mass_of_input_water_flows_from_heat_generator_in_kg: 0.0, ..request };
        assert_eq!(calculate_mean_water_temperature_in_water_storage(idle), 40.0);
        // Four equal masses at 40, 60, 80 and 20 °C again average 50 °C.
        let all_four = MeanTemperatureRequest {
            water_temperature_input_of_secondary_side_in_celsius: 20.0,
            mass_of_input_water_flows_of_secondary_side_in_kg: 100.0,
            water_temperature_from_secondary_heat_generator_in_celsius: 80.0,
            mass_of_input_water_flows_from_secondary_heat_generator_in_kg: 100.0,
            ..request
        };
        assert_eq!(calculate_mean_water_temperature_in_water_storage(all_four), 50.0);
    }

    /// A thermal energy that divides in the wrong order, or a cumulative total that drops a step, keeps the wrong
    /// Wh total.
    #[test]
    fn thermal_energies_follow_the_heat_capacity_law_and_python_s_operation_order() {
        let c = hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K;
        let joules_per_watt_hour = hydronics::JOULES_PER_WATT_HOUR;
        // 4180 J/(kg K) × 248 kg × 35 K = 36 282 400 J; one Wh is 3600 J.
        assert_eq!(calculate_thermal_energy_in_storage(248.0, 35.0), 36_282_400.0 / joules_per_watt_hour);
        // 18 kg lifted 10 K holds 752 400 J = 209 Wh. Python multiplies by 1/3600 first, so its result is the
        // next float above 209; dividing at the end gives exactly 209. That one-bit difference is the order.
        let python_order = (1.0 / joules_per_watt_hour) * c * 18.0 * 10.0;
        let divided_at_the_end = c * 18.0 * 10.0 / joules_per_watt_hour;
        assert_eq!(divided_at_the_end, 209.0);
        assert_eq!(python_order.to_bits(), (209.0f64).to_bits() + 1);
        assert_eq!(calculate_thermal_energy_of_water_flow(18.0, 10.0), python_order);
        assert_ne!(calculate_thermal_energy_of_water_flow(18.0, 10.0), divided_at_the_end);
        // The reported increase is the sum of the steps: 900.5 + 100 - 200 + 50 = 850.5 Wh.
        let mut previous = 900.5;
        for step in [100.0, -200.0, 50.0] {
            let current = previous + step;
            assert_eq!(calculate_thermal_energy_increase_or_decrease_in_storage(current, previous), step);
            previous = current;
        }
        assert_eq!(previous, 850.5);
    }

    /// An outlet that blends with the wrong factor, or with factors that do not sum to one, ignores the step length.
    #[test]
    fn the_water_output_temperature_is_the_weighted_blend() {
        let request = WaterOutputTemperatureRequest {
            mean_water_temperature_in_water_storage_in_celsius: 40.0,
            mixing_factor_water_input_portion: 0.75,
            mixing_factor_water_storage_portion: 0.25,
            water_input_temperature_in_celsius: 20.0,
        };
        // 0.75 × 20 °C + 0.25 × 40 °C = 25 °C.
        assert_eq!(calculate_water_output_temperature(request), 25.0);
        let stored = 60.0 / SECONDS_PER_HOUR;
        let incoming = 1.0 - stored;
        let one_minute = WaterOutputTemperatureRequest {
            mean_water_temperature_in_water_storage_in_celsius: 35.0,
            mixing_factor_water_input_portion: incoming,
            mixing_factor_water_storage_portion: stored,
            water_input_temperature_in_celsius: 31.0,
        };
        assert_eq!(incoming + stored, 1.0);
        assert_eq!(calculate_water_output_temperature(one_minute), incoming * 31.0 + stored * 35.0);
    }

    /// A circuit power that omits the flow or reverses the lift bills zero demand as heat, or heat as cooling.
    #[test]
    fn circuit_power_is_mass_flow_times_specific_heat_times_the_lift() {
        let c = hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K;
        let request = ThermalPowerRequest {
            water_mass_flow_in_kg_per_s: 0.5,
            water_temperature_cold_in_celsius: 30.0,
            water_temperature_hot_in_celsius: 40.0,
        };
        // 0.5 kg/s × 4180 J/(kg K) × 10 K = 20 900 W; no flow gives no power.
        assert_eq!(calculate_thermal_power_of_water_flow(request), 0.5 * c * 10.0);
        assert_eq!(calculate_thermal_power_of_water_flow(request), 20_900.0);
        let idle = ThermalPowerRequest { water_mass_flow_in_kg_per_s: 0.0, ..request };
        assert_eq!(calculate_thermal_power_of_water_flow(idle), 0.0);
        let reversed = ThermalPowerRequest {
            water_temperature_cold_in_celsius: 40.0,
            water_temperature_hot_in_celsius: 30.0,
            ..request
        };
        assert_eq!(calculate_thermal_power_of_water_flow(reversed), -20_900.0);
    }

    /// A standby loss that drops the surface or the ambient difference, or divides by mass instead of heat capacity,
    /// cools the buffer at the wrong rate.
    #[test]
    fn standby_loss_is_h_a_delta_t_and_its_temperature_loss_divides_by_heat_capacity() {
        let c = hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K;
        let request = HeatLossRequest {
            storage_surface_in_m2: 2.0,
            mean_water_temperature_in_water_storage_in_celsius: 35.0,
            heat_transfer_coefficient_in_watt_per_m2_per_kelvin: 2.0,
            ambient_temperature_in_celsius: 20.0,
            mass_in_storage_in_kg: 100.0,
        };
        // h A (T - T_amb) = 2 × 2 × 15 = 60 W; Q = m c delta T gives 60/(4180 × 100) K/s.
        assert_eq!(calculate_heat_loss_in_watt(&request), 60.0);
        assert_eq!(calculate_heat_loss_and_temperature_loss(request), (60.0, 60.0 / (c * 100.0)));
        let isothermal = HeatLossRequest { ambient_temperature_in_celsius: 35.0, ..request };
        assert_eq!(calculate_heat_loss_in_watt(&isothermal), 0.0);
        assert_eq!(calculate_heat_loss_and_temperature_loss(isothermal), (0.0, 0.0));
    }

    /// A circuit booked on the step mean instead of `T0`, or a loss or drawn term with the wrong sign, breaks the
    /// start-of-step node's energy balance.
    #[test]
    fn start_of_step_node_step_books_each_circuit_on_t0() {
        let c = hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K;
        let heat_capacity = 100.0 * c;
        let dt = 10.0;
        let request = StartOfStepNodeRequest {
            t0_c: 40.0,
            inflows: [
                Inflow { mass_flow_kg_per_s: 1.0, temperature_c: 50.0 },
                Inflow::none(),
                Inflow { mass_flow_kg_per_s: 0.5, temperature_c: 30.0 },
            ],
            ua_w_per_k: 2.0,
            t_amb_c: 40.0,
            dt_s: dt,
            heat_capacity_j_per_k: heat_capacity,
            heat_drawn_w: 0.0,
        };
        let node = start_of_step_node_step(&request).expect("non-negative flows");
        let charge = 1.0 * c * 10.0 * dt;
        let cooling = 0.5 * c * 10.0 * dt;
        // 418 000 J in from the generator, 0 J from the idle circuit, 209 000 J out to the distribution.
        assert_eq!(node.heat_in_j_per_inflow, [charge, 0.0, -cooling]);
        assert_eq!(node.loss_j, 0.0);
        assert_eq!(node.heat_drawn_j, 0.0);
        // (418 000 J - 209 000 J) / (100 kg × 4180 J/(kg K)) = 0.5 K.
        assert_eq!(node.t_end_c, 40.5);
        let with_demand =
            start_of_step_node_step(&StartOfStepNodeRequest { heat_drawn_w: 100.0, ..request }).expect("a demand");
        assert_eq!(with_demand.heat_drawn_j, 100.0 * dt);
        assert!(with_demand.t_end_c < node.t_end_c);
    }

    /// A left-to-right sum in place of Python's `math.fsum` loses a small circuit's heat between two cancelling
    /// large ones, and so loses the whole temperature change.
    #[test]
    fn start_of_step_node_step_sums_in_the_inflows_order_with_fsum() {
        let c = hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K;
        let request = StartOfStepNodeRequest {
            t0_c: 40.0,
            inflows: [
                Inflow { mass_flow_kg_per_s: 1e20, temperature_c: 41.0 },
                Inflow { mass_flow_kg_per_s: 1.0, temperature_c: 41.0 },
                Inflow { mass_flow_kg_per_s: 1e20, temperature_c: 39.0 },
            ],
            ua_w_per_k: 0.0,
            t_amb_c: 40.0,
            dt_s: 1.0,
            heat_capacity_j_per_k: c,
            heat_drawn_w: 0.0,
        };
        let node = start_of_step_node_step(&request).expect("non-negative flows");
        let big = 1e20 * c * 1.0 * request.dt_s;
        let small = 1.0 * c * 1.0 * request.dt_s;
        assert_eq!(node.heat_in_j_per_inflow, [big, small, -big]);
        // big + small rounds back to big, then big cancels: a left-to-right sum loses all 4180 J.
        let naive = big + small + (-big);
        assert_eq!(naive, 0.0);
        assert_eq!(fsum(&[big, small, -big, -0.0, -0.0]).expect("a finite sum"), small);
        // fsum keeps the middle circuit's 4180 J, which heats 1 kg of water by exactly 1 K.
        assert_eq!(node.t_end_c, 41.0);
        assert_ne!(node.t_end_c, request.t0_c + naive / c);
    }

    /// An infinity refused instead of summed, a NaN refused instead of passed through, or opposing infinities that
    /// do not raise Python's ValueError takes the wrong branch of `math.fsum` or of the flow check.
    #[test]
    fn start_of_step_node_non_finite_edges_follow_python_branches() {
        let infinite = start_of_step_node_step(&one_inflow_request(f64::INFINITY, 41.0))
            .expect("an infinite flow is not negative");
        assert_eq!(infinite.heat_in_j_per_inflow[0], f64::INFINITY);
        assert_eq!(infinite.t_end_c, f64::INFINITY);
        let nan = start_of_step_node_step(&one_inflow_request(f64::NAN, 41.0)).expect("NaN is not negative");
        assert!(nan.heat_in_j_per_inflow[0].is_nan());
        assert!(nan.t_end_c.is_nan());
        let opposing = StartOfStepNodeRequest {
            inflows: [
                Inflow { mass_flow_kg_per_s: f64::INFINITY, temperature_c: 41.0 },
                Inflow { mass_flow_kg_per_s: f64::INFINITY, temperature_c: 39.0 },
                Inflow::none(),
            ],
            ..one_inflow_request(0.0, 40.0)
        };
        let refusal = start_of_step_node_step(&opposing).expect_err("Python's fsum refuses -inf + inf");
        assert_eq!(refusal.class_name, "ValueError");
        assert_eq!(refusal.message, "-inf + inf in fsum");
        let refusal = start_of_step_node_step(&one_inflow_request(f64::NEG_INFINITY, 41.0))
            .expect_err("a negative infinite flow is refused");
        assert_eq!(refusal.class_name, "NegativeMassFlowError");
        assert!(refusal.message.contains("mass_flow_kg_per_s must be >= 0 kg/s"), "{refusal}");
        assert!(refusal.python_message().starts_with("NegativeMassFlowError: "), "{refusal}");
    }

    /// A `-0.0` flow refused as negative, or a subnormal flow rounded into a refusal, changes Python's zero-demand
    /// branch and its sign of zero.
    #[test]
    fn start_of_step_node_zero_and_subnormal_flows_follow_python_branches() {
        let request = one_inflow_request(-0.0, 41.0);
        let node = start_of_step_node_step(&request).expect("-0.0 is not negative");
        assert_eq!(node.heat_in_j_per_inflow[0].to_bits(), (-0.0f64).to_bits());
        assert_eq!(node.t_end_c, request.t0_c);
        let subnormal = start_of_step_node_step(&one_inflow_request(f64::from_bits(1), 41.0))
            .expect("a subnormal flow is not negative");
        assert!(subnormal.heat_in_j_per_inflow[0] > 0.0);
        assert!(subnormal.heat_in_j_per_inflow[0] < f64::MIN_POSITIVE);
        // The heat is too small to change 1 kg of water's temperature by one subnormal of a kelvin.
        assert_eq!(subnormal.t_end_c, 40.0);
    }

    /// A location that reads another temperature input, or publishes its standby heat on both loss outputs, sends
    /// the wrong heat to the building and to the house's losses.
    #[test]
    fn surroundings_read_the_location_input_and_publish_on_its_output() {
        for (location, port_name, ambient, to_heated_zone) in [
            ("unheated_space", UNHEATED_CELLAR_TEMPERATURE_IN_CELSIUS, CELLAR_AIR_IN_CELSIUS, false),
            ("heated_zone", INDOOR_AIR_TEMPERATURE_IN_CELSIUS, INDOOR_AIR_IN_CELSIUS, true),
            ("outdoors", OUTSIDE_AIR_TEMPERATURE_IN_CELSIUS, OUTSIDE_AIR_IN_CELSIUS, false),
        ] {
            let (handover, mut twin) = twin_edited(|value| {
                value["config"]["installation_location"] = json!(location);
            });
            assert_eq!(twin.surrounding_temperature.name, port_name);
            let outputs = simulate(&mut twin, &EXAMPLE_INPUTS);
            assert_eq!(output(&handover, &outputs, "SurroundingTemperatureInCelsius"), ambient);
            let loss = node_loss_in_watt(&twin, INITIAL_TEMPERATURE_IN_CELSIUS, ambient);
            if to_heated_zone {
                assert_eq!(output(&handover, &outputs, "HeatToHeatedZoneInWatt"), loss);
                assert_eq!(output(&handover, &outputs, "HeatLossInWatt"), 0.0);
            } else {
                assert_eq!(output(&handover, &outputs, "HeatToHeatedZoneInWatt"), 0.0);
                assert_eq!(output(&handover, &outputs, "HeatLossInWatt"), loss);
            }
        }
    }

    /// A series buffer that invents generator streams, or fails to pass the distribution's flow on, moves water it
    /// does not have and bills heat that no circuit carried.
    #[test]
    fn a_series_buffer_has_no_generator_streams_and_publishes_zero_flows() {
        let (handover, mut twin) = twin_edited(make_series);
        assert!(twin.generator_inputs.is_none());
        assert_eq!(
            twin.circuit_inflows(&SERIES_INPUTS),
            [Inflow::none(), Inflow::none(), Inflow { mass_flow_kg_per_s: 0.5, temperature_c: 31.0 }]
        );
        let outputs = simulate(&mut twin, &SERIES_INPUTS);
        assert_eq!(output(&handover, &outputs, "WaterMassFlowRateToHeatGenerator"), 0.0);
        assert_eq!(output(&handover, &outputs, "WaterMassFlowRateToSecondaryHeatGenerator"), 0.0);
        assert_eq!(output(&handover, &outputs, "WaterMassFlowRateToHeatDistributionSystem"), 0.5);
        assert_eq!(output(&handover, &outputs, "ThermalEnergyFromHeatGenerator"), 0.0);
        assert_eq!(output(&handover, &outputs, "ThermalEnergyFromSecondaryHeatGenerator"), 0.0);
        assert_eq!(output(&handover, &outputs, "WaterTemperatureToHeatGenerator"), INITIAL_TEMPERATURE_IN_CELSIUS);
        assert_eq!(output(&handover, &outputs, "WaterTemperatureToHeatDistribution"), INITIAL_TEMPERATURE_IN_CELSIUS);
    }

    /// A model chosen by the step length alone, instead of by `runs_part_load`'s strict threshold, publishes the
    /// start temperature where a mixed node must publish its step mean and breaks the node's energy balance.
    #[test]
    fn the_part_load_threshold_chooses_the_model_not_the_step_length() {
        for (threshold, expected) in [(30.0, true), (60.0, false), (600.0, false)] {
            let (_, twin) = twin_edited(|value| {
                set_seconds(value, 60);
                value["simulation_parameters"]["part_load_above_seconds"] = json!(threshold);
            });
            assert_eq!(twin.runs_start_of_step_node, expected, "threshold {threshold}");
        }
        let no_secondary =
            [("WaterTemperatureFromSecondaryHeatGenerator", 0.0), ("WaterMassFlowRateFromSecondaryHeatGenerator", 0.0)];
        let (short, mut short_twin) = twin_edited(|value| {
            set_seconds(value, 60);
            value["simulation_parameters"]["part_load_above_seconds"] = json!(30.0);
        });
        let outputs = simulate(&mut short_twin, &example_inputs(&short, &no_secondary));
        assert_eq!(output(&short, &outputs, "WaterTemperatureToHeatDistribution"), INITIAL_TEMPERATURE_IN_CELSIUS);

        let (long, mut long_twin) = twin_edited(|value| {
            set_seconds(value, 60);
            value["simulation_parameters"]["part_load_above_seconds"] = json!(60.0);
        });
        let outputs = simulate(&mut long_twin, &example_inputs(&long, &no_secondary));
        let step_mean = output(&long, &outputs, "WaterTemperatureToHeatDistribution");
        let end = output(&long, &outputs, "WaterTemperatureAtEndOfStepInCelsius");
        assert!(step_mean > INITIAL_TEMPERATURE_IN_CELSIUS && step_mean < 45.0, "{step_mean}");
        assert!(end > step_mean, "{end} against {step_mean}");
        let heats_in_watt_hour = output(&long, &outputs, "ThermalEnergyFromHeatGenerator")
            + output(&long, &outputs, "ThermalEnergyFromSecondaryHeatGenerator")
            + output(&long, &outputs, "ThermalEnergyFromHeatDistribution");
        let loss_in_watt =
            output(&long, &outputs, "HeatLossInWatt") + output(&long, &outputs, "HeatToHeatedZoneInWatt");
        let expected_increase = heats_in_watt_hour - loss_in_watt * 60.0 / hydronics::JOULES_PER_WATT_HOUR;
        assert_close(output(&long, &outputs, "ThermalEnergyIncreaseInStorage"), expected_increase, "node balance");
    }

    /// A start-of-step node that clips or refuses its runaway end temperature, or that books the distribution on
    /// the new temperature instead of `T0`, hides the law's growing, sign-alternating recurrence.
    #[test]
    fn a_diverging_buffer_stays_diverging() {
        let (handover, mut twin) = twin_edited(|value| {
            value["config"]["volume_heating_water_storage_in_liter"] = json!(60.0);
            value["config"]["installation_location"] = json!("heated_zone");
        });
        let inputs = example_inputs(
            &handover,
            &[
                ("WaterTemperatureFromHeatGenerator", 0.0),
                ("WaterMassFlowRateFromHeatGenerator", 0.0),
                ("WaterTemperatureFromSecondaryHeatGenerator", 0.0),
                ("WaterMassFlowRateFromSecondaryHeatGenerator", 0.0),
                ("IndoorAirTemperatureInCelsius", INDOOR_AIR_IN_CELSIUS),
            ],
        );
        let c = hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K;
        let mass_flow = 0.5;
        let inflow_temperature = 31.0;
        let ambient = INDOOR_AIR_IN_CELSIUS;
        let dt = twin.seconds_per_timestep;
        let capacity = twin.heat_capacity_in_joule_per_kelvin;
        let ua = twin.heat_loss_coefficient_in_watt_per_kelvin;
        // T_next = [1 - (m c + UA) dt / C] T0 + (m c T_in + UA T_amb) dt / C. The multiplier is below -1 for
        // this 60 l vessel at 900 s, so the deviation from the flow's equilibrium grows and flips sign.
        let multiplier = 1.0 - (mass_flow * c + ua) * dt / capacity;
        let equilibrium = (mass_flow * c * inflow_temperature + ua * ambient) / (mass_flow * c + ua);
        assert!(multiplier < -1.0, "{multiplier}");
        let mut temperature = twin.state.current.mean_water_temperature_in_celsius;
        for timestep in 0..5_i64 {
            twin.save_state();
            twin.restore_state();
            assert_eq!(twin.state.current.mean_water_temperature_in_celsius, temperature);
            let mut outputs = Outputs::new(handover.output_names.len());
            twin.simulate(Step { timestep, force_convergence: false }, &inputs, &mut outputs)
                .expect("no clipping and no refusal");
            let heat = mass_flow * c * (inflow_temperature - temperature) * dt;
            let loss = ua * (temperature - ambient) * dt;
            let net = fsum(&[0.0, 0.0, heat, -loss, -0.0]).expect("a finite sum");
            let expected = temperature + net / capacity;
            let end = output(&handover, &outputs, "WaterTemperatureAtEndOfStepInCelsius");
            assert_eq!(end, expected);
            assert_eq!(twin.state.current.mean_water_temperature_in_celsius, expected);
            assert!((expected - equilibrium) * (temperature - equilibrium) < 0.0);
            assert!((expected - equilibrium).abs() > (temperature - equilibrium).abs());
            temperature = expected;
        }
    }
}

/// `_buffer_volume_in_liter`: the generator's maximal power in kW times the litres per kW of `Self("sizing_option")`.
///
/// # Errors
/// A `ConfigSizingError` for an absent maximal power or own-fields view, a `TypeError` for a non-numeric power, or
/// a `ValueError` for a sizing option the table does not cover.
pub fn _buffer_volume_in_liter(
    ctx: &SizingContext,
    own: Option<&dyn OwnFieldsView>,
    _paths: &RunPaths,
) -> Result<Value, Refusal> {
    let power = ctx.one("maximal_thermal_power_in_watt")?;
    if power.is_null() {
        return Err(ConfigSizingError::new(
            "a buffer vessel is sized from 'maximal_thermal_power_in_watt', which this context does not carry. \
             Resolve the storage configuration against a context the heat generator contributed to, or pin \
             'volume_heating_water_storage_in_liter' to the vessel's volume.",
        ));
    }
    let maximal_thermal_power_in_watt = as_f64(&power)?;
    let sizing_option = own_str(own, "sizing_option")?;
    let litres_per_kilowatt = SimpleHotWaterStorageConfig::LITRES_PER_KILOWATT_BY_SIZING_OPTION
        .iter()
        .find(|(option, _)| *option == sizing_option)
        .map(|(_, litres)| *litres);
    let Some(litres_per_kilowatt) = litres_per_kilowatt else {
        let known = SimpleHotWaterStorageConfig::LITRES_PER_KILOWATT_BY_SIZING_OPTION
            .iter()
            .map(|(option, _)| *option)
            .collect::<Vec<_>>()
            .join(", ");
        return Err(Refusal::value_error(format!(
            "No litres-per-kilowatt figure is known for the sizing option {sizing_option}, so a buffer vessel for it \
             cannot be sized. The kinds of generator this table covers are: {known}."
        )));
    };
    let volume = maximal_thermal_power_in_watt / SimpleHotWaterStorageConfig::WATT_PER_KILOWATT * litres_per_kilowatt;
    Ok(Value::from(py_round(volume, 2)))
}

/// One sibling value a function law reads through the resolver's own-fields view.
fn own_value<'a>(own: Option<&'a dyn OwnFieldsView>, field_name: &str) -> Result<&'a Value, Refusal> {
    let view = own.ok_or_else(|| {
        ConfigSizingError::new(format!(
            "the law reads the sibling field '{field_name}', which is only available while a config is being \
             resolved; use resolve_config."
        ))
    })?;
    view.value_of(field_name)
}

/// One string sibling a function law reads through the resolver's own-fields view.
fn own_str<'a>(own: Option<&'a dyn OwnFieldsView>, field_name: &str) -> Result<&'a str, Refusal> {
    let value = own_value(own, field_name)?;
    value.as_str().ok_or_else(|| {
        Refusal::new("TypeError", format!("the sibling field '{field_name}' is not a string, got {value}."))
    })
}

#[cfg(test)]
mod sizing_tests {
    use super::*;
    use std::collections::{BTreeMap, BTreeSet};

    /// The volume is the generator's power in kW times the table's litres per kW, rounded to two decimals.
    #[test]
    fn the_buffer_volume_scales_with_the_generator_s_power_and_the_option_s_factor() {
        let mut ctx = SizingContext::default();
        let power = 2.0 * SimpleHotWaterStorageConfig::WATT_PER_KILOWATT;
        ctx.set("maximal_thermal_power_in_watt", Value::from(power)).expect("a power");
        let own = TestOwn(BTreeMap::from([(
            String::from("sizing_option"),
            Value::String(String::from("SIZE_ACCORDING_TO_HEAT_PUMP")),
        )]));
        let volume = _buffer_volume_in_liter(&ctx, Some(&own), &test_paths()).expect("a volume");
        let factor = SimpleHotWaterStorageConfig::LITRES_PER_KILOWATT_BY_SIZING_OPTION[0].1;
        assert_eq!(volume.as_f64(), Some(py_round(power / SimpleHotWaterStorageConfig::WATT_PER_KILOWATT * factor, 2)));
    }

    /// An option the table does not cover is refused naming the options it does cover.
    #[test]
    fn an_unknown_sizing_option_is_refused() {
        let mut ctx = SizingContext::default();
        ctx.set("maximal_thermal_power_in_watt", Value::from(1.0)).expect("a power");
        let own = TestOwn(BTreeMap::from([(String::from("sizing_option"), Value::String(String::from("UNKNOWN")))]));
        let refusal = _buffer_volume_in_liter(&ctx, Some(&own), &test_paths()).expect_err("an unknown option");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("SIZE_ACCORDING_TO_HEAT_PUMP"), "{}", refusal.message);
    }

    fn test_paths() -> RunPaths {
        RunPaths::new("/inputs", "/results", "/inputs/cache", "/work")
    }

    /// A small own-fields view for the function law's test.
    struct TestOwn(BTreeMap<String, Value>);

    impl OwnFieldsView for TestOwn {
        fn value_of(&self, field_name: &str) -> Result<&Value, Refusal> {
            self.0.get(field_name).ok_or_else(|| Refusal::new("KeyError", format!("no {field_name}")))
        }

        fn known_fields(&self) -> BTreeSet<String> {
            self.0.keys().cloned().collect()
        }
    }
}
