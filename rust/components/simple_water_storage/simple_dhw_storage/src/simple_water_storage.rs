//! The hot-water tank as a whole Rust component, mirroring `hisim/components/simple_water_storage.py`.
//!
//! [`DhwStorageTwin`] is built from the component's interface alone: its realized configuration, the run's
//! simulation parameters and its ports. Its constructor does what `SimpleDHWStorage.__init__`, `build()` and
//! `i_prepare_simulation` do: it decodes the configuration, derives the water mass, heat capacity, loss coefficient,
//! tap and mains temperatures and step length, starts the state at the tank's initial temperature, picks the
//! surrounding-temperature input from the installation location and refuses a secondary coil wired by half. It then
//! reads the two charging coils, the household's draw and that surrounding temperature, solves the tap valve on the
//! tank's own step mean and publishes every heat from the same node step. `ValveDraw`, `TemperatureRange`,
//! `IllinoisSide`, `DhwTankStep`, `DhwTankProperties` and `DhwTankState` are the Python module's value objects.
//! `publish_surroundings`, which `SimpleWaterStorage` shares with the space-heating buffer, lives here too.
//!
//! Every expression keeps Python's order of operations: Python's `min`/`max` come from
//! [`hisim_component::numbers`] and the mixed node's arithmetic from [`hisim_hydronics::engine`]. The step ignores
//! `force_convergence` and writes only to its state and outputs, so every pass of a timestep starts from the same
//! saved temperature.

use hisim_component::loadtypes::InstallationLocation;
use hisim_component::numbers::{py_float_repr, py_max, py_min};
use hisim_component::{
    Component, Declaration, Fields, Handover, InputPort, Memento, Outputs, Refusal, SimulationParameters, StateRecord,
    StateValue, Step,
};
use hisim_hydronics::engine as hydronics;
use hisim_hydronics::engine::NodeStep;

use crate::configuration;
use crate::ports::{DhwStorageInputs, DhwStorageOutputs};

/// `SimpleDHWStorage.TAP_SOLVE_TOLERANCE_IN_KELVIN`: the tap solve's largest accepted residual, in K.
pub const TAP_SOLVE_TOLERANCE_IN_KELVIN: f64 = 1e-10;

/// `SimpleDHWStorage.TAP_SOLVE_MAXIMUM_ITERATIONS`: the most evaluations inside the bracket before the solve fails.
pub const TAP_SOLVE_MAXIMUM_ITERATIONS: usize = 200;

/// `SimpleDHWStorage.INITIAL_TEMPERATURE_IN_CELSIUS`: the tank's temperature before its first step, in °C.
pub const INITIAL_TEMPERATURE_IN_CELSIUS: f64 = 50.0;

/// `SimpleWaterStorage.IndoorAirTemperatureInCelsius`: the building's air temperature at the start of the step.
pub use crate::ports::INDOOR_AIR_TEMPERATURE_IN_CELSIUS;
/// `SimpleWaterStorage.OutsideAirTemperatureInCelsius`: the weather's outside temperature.
pub use crate::ports::OUTSIDE_AIR_TEMPERATURE_IN_CELSIUS;
/// `SimpleWaterStorage.UnheatedCellarTemperatureInCelsius`: the temperature of the building's unheated cellar.
pub use crate::ports::UNHEATED_CELLAR_TEMPERATURE_IN_CELSIUS;

/// `SimpleWaterStorage.calculate_surface_area_of_storage`: cubic metres in one litre.
const CUBIC_METERS_PER_LITER: f64 = 1e-3;

/// `SimpleWaterStorage.calculate_surface_area_of_storage`: the cylinder's height in radii, `h = 4 r`.
const HEIGHT_IN_RADII: f64 = 4.0;

/// `SimpleWaterStorage.calculate_surface_area_of_storage`: the cube root's exponent, Python's `1 / 3`.
const CUBE_ROOT_EXPONENT: f64 = 1.0 / 3.0;

/// `np.pi`, the ratio of a circle's circumference to its diameter.
const PI: f64 = std::f64::consts::PI;

/// `SimpleDHWStorageConfig.volume_heating_water_storage_in_liter`: the field `build()` reads.
pub(crate) const VOLUME_FIELD: &str = "volume_heating_water_storage_in_liter";

/// `SimpleDHWStorageConfig.installation_location`: the field `__init__` reads.
pub(crate) const LOCATION_FIELD: &str = "installation_location";

/// `SimpleDHWStorageConfig.heat_transfer_coefficient_in_watt_per_m2_per_kelvin`: the field `build()` reads.
const HEAT_TRANSFER_FIELD: &str = "heat_transfer_coefficient_in_watt_per_m2_per_kelvin";

/// What a thermostatic tap valve lets out of a tank for one hot-water demand (`ValveDraw`).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ValveDraw {
    /// The tank water the valve lets out, in kg/s, between 0 and the demand.
    pub hot_water_kg_per_s: f64,
    /// The share of the demand's heat left unmet, dimensionless, between 0 and 1.
    pub unmet_fraction: f64,
}

/// The keyword-only arguments of `mixing_valve_draw`, all temperatures or flows in the units Python names.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct MixingValveRequest {
    /// The tank temperature the valve sees, in °C.
    pub t_tank_c: f64,
    /// The temperature the household asks its warm water at, in °C.
    pub t_warm_c: f64,
    /// The mains water temperature, in °C, below `t_warm_c`.
    pub t_cold_c: f64,
    /// The warm water the household asks for, in kg/s.
    pub demand_kg_per_s: f64,
}

/// The range of the temperatures a node mixes over one step, in °C (`TemperatureRange`).
///
/// A fully mixed node relaxes towards a weighted mean of its inflow and surrounding temperatures, so its step mean
/// and end temperature never leave this range; it brackets the tank's tap solve.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct TemperatureRange {
    /// The lowest temperature the node mixes, in °C.
    pub low_c: f64,
    /// The highest temperature the node mixes, in °C.
    pub high_c: f64,
}

impl TemperatureRange {
    /// Return the range of a node's start temperature, its flowing inflows and its fixed temperatures, in °C.
    ///
    /// The temperatures are `[t0_c, *fixed_temperatures_c]` followed by the temperature of every inflow whose mass
    /// flow is above 0 kg/s. Python's `min` and `max` keep the first value on a tie and skip a NaN that comes later,
    /// so the fold starts at the first temperature and uses [`py_min`] and [`py_max`].
    pub fn of_node(t0_c: f64, inflows: &[(f64, f64)], fixed_temperatures_c: &[f64]) -> Self {
        let mut temperatures_c = Vec::with_capacity(1 + fixed_temperatures_c.len() + inflows.len());
        temperatures_c.push(t0_c);
        temperatures_c.extend_from_slice(fixed_temperatures_c);
        temperatures_c.extend(
            inflows
                .iter()
                .filter(|(mass_flow_kg_per_s, _temperature_c)| *mass_flow_kg_per_s > 0.0)
                .map(|(_mass_flow_kg_per_s, temperature_c)| *temperature_c),
        );
        let low_c = temperatures_c.iter().skip(1).fold(t0_c, |low, temperature_c| py_min(low, *temperature_c));
        let high_c = temperatures_c.iter().skip(1).fold(t0_c, |high, temperature_c| py_max(high, *temperature_c));
        Self { low_c, high_c }
    }
}

hisim_component::python_enum! {
    /// Which end of the bracket the Illinois method moved last, or none yet (`IllinoisSide`).
    ///
    /// The Illinois variant of regula falsi halves the residual kept at one end of the bracket when the other end
    /// moved twice in a row, which keeps a convex residual from stalling the method at one end.
    pub enum IllinoisSide = "IllinoisSide" {
        None = ("NONE", "none", ["NONE", "none"]),
        Low = ("LOW", "low", ["LOW", "low"]),
        High = ("HIGH", "high", ["HIGH", "high"]),
    }
}

/// The keyword-only arguments of `solve_bracketed_fixed_point` that are not functions.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct FixedPointRequest {
    /// The low end of the bracket, in °C.
    pub low_c: f64,
    /// The high end of the bracket, in °C, at least `low_c`.
    pub high_c: f64,
    /// The largest residual accepted, in K.
    pub tolerance_k: f64,
    /// The most evaluations inside the bracket before the solve fails.
    pub maximum_evaluations: usize,
}

/// One step of the hot-water tank: the node step, the hot water its tap valve let out, and the unmet share
/// (`DhwTankStep`).
#[derive(Debug, Clone, PartialEq)]
pub struct DhwTankStep {
    /// The tank's node step, with the mains refill as its last inflow.
    pub node: NodeStep,
    /// The tank water the tap valve let out, in kg/s.
    pub hot_water_mass_flow_in_kg_per_second: f64,
    /// The share of the household's hot-water heat demand left unmet, dimensionless.
    pub unmet_fraction: f64,
}

/// The constants of a hot-water tank that one tank step computes with (`DhwTankProperties`).
///
/// Built once by [`build`] from the configuration and the run's step length, as Python's `SimpleDHWStorage.build()`
/// computes them in `__init__`. The surrounding temperature is not one of them: it is an input of the step.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct DhwTankProperties {
    /// The tank's heat capacity `C = M c`, in J/K.
    pub heat_capacity_in_joule_per_kelvin: f64,
    /// The tank's loss coefficient `UA` to its surroundings, in W/K.
    pub loss_coefficient_in_watt_per_kelvin: f64,
    /// The temperature the household asks its warm water at, in °C.
    pub tap_temperature_in_celsius: f64,
    /// The temperature of the mains water that refills the tank, in °C.
    pub mains_water_temperature_in_celsius: f64,
    /// The step length the node integrates over, in s.
    pub seconds_per_timestep: f64,
}

hisim_component::state_record! {
    /// The hot-water tank's state between steps (`DhwTankState`): its temperature at the start of the step.
    ///
    /// The `f64` field states the kind the Python dataclass declares (`float`); a whole component's hand-over
    /// carries no `state_types` to check it against. The constructor starts both copies at
    /// [`INITIAL_TEMPERATURE_IN_CELSIUS`], as `DhwTankState` and `dataclasses.replace` do in Python.
    pub struct DhwTankState {
        /// The tank's temperature at the start of the step, `T0`, in °C.
        temperature_at_start_of_step_in_celsius: f64,
    }
}

/// The conditions of one tank step: its inputs and the temperature its state holds at the start of the step.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct TankStepConditions {
    /// The tank's temperature at the start of the step, in °C.
    pub start_temperature_in_celsius: f64,
    /// The primary and secondary charging coils, as `(mass flow in kg/s, supply temperature in °C)`.
    pub generator_inflows: [(f64, f64); 2],
    /// The warm water the household asks for, in kg/s.
    pub demand_in_kg_per_second: f64,
    /// The temperature of the tank's surroundings, in °C.
    pub surrounding_temperature_in_celsius: f64,
}

/// `SimpleDHWStorage.mixing_valve_draw`: return the hot water a thermostatic tap valve draws from a tank and the
/// share of the demand left unmet.
///
/// Above the warm temperature the valve blends tank and mains water, `m_hot = m_d (T_warm - T_cold) /
/// (T_tank - T_cold)`; between the warm and the cold temperature all of the demand passes unmixed and the unmet
/// fraction is `(T_warm - T_tank) / (T_warm - T_cold)`; at or below the cold temperature nothing is drawn and the
/// unmet fraction is 1.
///
/// # Errors
/// A `ValveTemperatureOrderError` refusal if the warm temperature is not above the cold one, or a
/// `NegativeDemandError` refusal for a negative demand, as Python raises.
pub fn mixing_valve_draw(request: &MixingValveRequest) -> Result<ValveDraw, Refusal> {
    if request.t_warm_c <= request.t_cold_c {
        return Err(Refusal::new(
            "ValveTemperatureOrderError",
            format!(
                "A mixing valve's warm temperature must be above its cold one, got t_warm_c={}, t_cold_c={}.",
                py_float_repr(request.t_warm_c),
                py_float_repr(request.t_cold_c)
            ),
        ));
    }
    if request.demand_kg_per_s < 0.0 {
        return Err(Refusal::new(
            "NegativeDemandError",
            format!("demand_kg_per_s must be >= 0, got {}.", py_float_repr(request.demand_kg_per_s)),
        ));
    }
    let span = request.t_warm_c - request.t_cold_c;
    if request.t_tank_c > request.t_warm_c {
        return Ok(ValveDraw {
            hot_water_kg_per_s: request.demand_kg_per_s * span / (request.t_tank_c - request.t_cold_c),
            unmet_fraction: 0.0,
        });
    }
    if request.t_tank_c > request.t_cold_c {
        return Ok(ValveDraw {
            hot_water_kg_per_s: request.demand_kg_per_s,
            unmet_fraction: (request.t_warm_c - request.t_tank_c) / span,
        });
    }
    Ok(ValveDraw { hot_water_kg_per_s: 0.0, unmet_fraction: 1.0 })
}

/// `SimpleDHWStorage.solve_bracketed_fixed_point`: return the evaluation at the fixed point `x = g(x)` of a
/// temperature map inside a bracket, in °C.
///
/// `evaluate(x)` computes a result for an assumed temperature and `image_c(result)` is `g(x)`, the temperature that
/// result implies. Both ends are evaluated first, low before high, and their residuals may end the solve early.
/// Otherwise the Illinois variant of regula falsi moves one end of the bracket at a time and halves the residual
/// kept at the other end after two moves of the same side. An evaluation whose residual or whose bracket is within
/// `tolerance_k` is returned.
///
/// # Errors
/// A `FixedPointNotFoundError` refusal after `maximum_evaluations` evaluations, or the refusal of an evaluation,
/// which stands for the Python exception it raises.
pub fn solve_bracketed_fixed_point<T>(
    evaluate: impl Fn(f64) -> Result<T, Refusal>,
    image_c: impl Fn(&T) -> f64,
    request: &FixedPointRequest,
) -> Result<T, Refusal> {
    let mut low_c = request.low_c;
    let mut high_c = request.high_c;
    let low_result = evaluate(low_c)?;
    let high_result = evaluate(high_c)?;
    let mut low_residual_k = image_c(&low_result) - low_c;
    let mut high_residual_k = image_c(&high_result) - high_c;
    if low_residual_k <= request.tolerance_k {
        return Ok(low_result);
    }
    if high_residual_k >= -request.tolerance_k {
        return Ok(high_result);
    }
    let mut moved_last = IllinoisSide::None;
    for _ in 0..request.maximum_evaluations {
        let assumed_c = (low_c * high_residual_k - high_c * low_residual_k) / (high_residual_k - low_residual_k);
        let candidate = evaluate(assumed_c)?;
        let residual_k = image_c(&candidate) - assumed_c;
        if residual_k.abs() <= request.tolerance_k || high_c - low_c <= request.tolerance_k {
            return Ok(candidate);
        }
        if residual_k > 0.0 {
            low_c = assumed_c;
            low_residual_k = residual_k;
            if moved_last == IllinoisSide::Low {
                high_residual_k /= 2.0;
            }
            moved_last = IllinoisSide::Low;
        } else {
            high_c = assumed_c;
            high_residual_k = residual_k;
            if moved_last == IllinoisSide::High {
                low_residual_k /= 2.0;
            }
            moved_last = IllinoisSide::High;
        }
    }
    Err(Refusal::new(
        "FixedPointNotFoundError",
        format!(
            "The fixed point did not converge within {} evaluations (bracket {} to {} °C).",
            request.maximum_evaluations,
            py_float_repr(low_c),
            py_float_repr(high_c)
        ),
    ))
}

/// Return the tank step with this hot water let out and refilled from the mains.
///
/// The inflows are the two charging coils in their order and, last, the mains refill; the node step takes them in
/// exactly that order, since Python's `solve_tank_step` appends the refill after `list(generator_inflows)`.
fn tank_step_with_draw(
    conditions: &TankStepConditions,
    tank: &DhwTankProperties,
    hot_water_in_kg_per_second: f64,
    unmet_fraction: f64,
) -> Result<DhwTankStep, Refusal> {
    let inflows = [
        conditions.generator_inflows[0],
        conditions.generator_inflows[1],
        (hot_water_in_kg_per_second, tank.mains_water_temperature_in_celsius),
    ];
    let node = hydronics::mixed_node_step(
        conditions.start_temperature_in_celsius,
        &inflows,
        tank.loss_coefficient_in_watt_per_kelvin,
        conditions.surrounding_temperature_in_celsius,
        tank.seconds_per_timestep,
        tank.heat_capacity_in_joule_per_kelvin,
    )?;
    Ok(DhwTankStep { node, hot_water_mass_flow_in_kg_per_second: hot_water_in_kg_per_second, unmet_fraction })
}

/// `SimpleDHWStorage.solve_tank_step`: return the tank's step with its charging circuits and its tap valve, solved on
/// its own step mean.
///
/// The tap valve's hot water depends on the step mean, which depends on the hot water through the node step. The
/// fixed point is solved within `TemperatureRange::of_node`, to `TAP_SOLVE_TOLERANCE_IN_KELVIN` and at most
/// `TAP_SOLVE_MAXIMUM_ITERATIONS` evaluations. Without a demand the node step is evaluated once with no hot water
/// and no unmet share.
///
/// # Errors
/// A `FixedPointNotFoundError` refusal when the solve does not converge, or the node step's refusal of a negative
/// coil flow or any other bad value.
pub fn solve_tank_step(conditions: &TankStepConditions, tank: &DhwTankProperties) -> Result<DhwTankStep, Refusal> {
    let tank_step_for = |hot_water_in_kg_per_second: f64, unmet_fraction: f64| {
        tank_step_with_draw(conditions, tank, hot_water_in_kg_per_second, unmet_fraction)
    };
    let tank_step_at = |assumed_mean_in_celsius: f64| -> Result<DhwTankStep, Refusal> {
        let draw = mixing_valve_draw(&MixingValveRequest {
            t_tank_c: assumed_mean_in_celsius,
            t_warm_c: tank.tap_temperature_in_celsius,
            t_cold_c: tank.mains_water_temperature_in_celsius,
            demand_kg_per_s: conditions.demand_in_kg_per_second,
        })?;
        tank_step_for(draw.hot_water_kg_per_s, draw.unmet_fraction)
    };
    if conditions.demand_in_kg_per_second <= 0.0 {
        return tank_step_for(0.0, 0.0);
    }
    let mixed_range = TemperatureRange::of_node(
        conditions.start_temperature_in_celsius,
        &conditions.generator_inflows,
        &[tank.mains_water_temperature_in_celsius, conditions.surrounding_temperature_in_celsius],
    );
    solve_bracketed_fixed_point(
        tank_step_at,
        |step: &DhwTankStep| step.node.t_mean_c,
        &FixedPointRequest {
            low_c: mixed_range.low_c,
            high_c: mixed_range.high_c,
            tolerance_k: TAP_SOLVE_TOLERANCE_IN_KELVIN,
            maximum_evaluations: TAP_SOLVE_MAXIMUM_ITERATIONS,
        },
    )
}

/// `SimpleDHWStorageConfig`: the fields of the realized configuration the tank's construction reads.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SimpleDHWStorageConfig {
    /// Heat the tank loses per square metre of surface and kelvin of difference, in W/(m² K).
    pub heat_transfer_coefficient_in_watt_per_m2_per_kelvin: f64,
    /// The tank's resolved volume, in l.
    pub volume_heating_water_storage_in_liter: f64,
    /// Where the tank stands, resolved from the building's technical room or pinned by the file.
    pub installation_location: InstallationLocation,
}

impl SimpleDHWStorageConfig {
    /// Read the realized configuration's three fields, in the order the dataclass declares them.
    ///
    /// A float field is read with [`Fields::f64_or_nan`] because strict JSON writes a NaN as `null`; the location's
    /// wire spelling is decoded by [`Fields::wire_enum`]. Python's reader has already resolved the two sized fields
    /// and validated the identity, so no sizing or decoder checks are repeated here.
    ///
    /// # Errors
    /// A `ValueError` refusal if a field is missing, is not of its declared type, or names no location member.
    pub fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        Ok(Self {
            heat_transfer_coefficient_in_watt_per_m2_per_kelvin: fields.f64_or_nan(HEAT_TRANSFER_FIELD)?,
            volume_heating_water_storage_in_liter: fields.f64_or_nan(VOLUME_FIELD)?,
            installation_location: fields.wire_enum::<InstallationLocation>(LOCATION_FIELD)?,
        })
    }
}

/// `SimpleDHWStorage.build`: derive the tank's constants from the configuration and the run's step length.
///
/// The water mass is the volume times water's density; the surface is that of a cylinder four radii high; the tap
/// temperature is the warm-water demand minus its approach difference; the loss coefficient is the configured heat
/// transfer coefficient times that surface. Python checks the constants once, in `DhwTankProperties.__post_init__`.
/// `Component::declare` calls this construction too, so a configuration Python's `__init__` refuses is refused
/// before any port is declared.
///
/// # Errors
/// A `ValueError` refusal for a tank that holds no water, or the hydronics refusal of a loss coefficient, step
/// length or heat capacity the node step cannot integrate with.
pub(crate) fn build(
    config: &SimpleDHWStorageConfig,
    seconds_per_timestep: f64,
    component_name: &str,
) -> Result<DhwTankProperties, Refusal> {
    let volume_in_liter = config.volume_heating_water_storage_in_liter;
    let water_mass_in_storage_in_kg = hydronics::WATER_DENSITY_KG_PER_LITER * volume_in_liter;
    refuse_a_tank_without_water(water_mass_in_storage_in_kg, component_name)?;
    let storage_surface_in_m2 = calculate_surface_area_of_storage(volume_in_liter);
    let tap_temperature_in_celsius = configuration::WW_TEMPERATURE_DEMAND - configuration::TEMPERATURE_DIFFERENCE_HOT;
    let tank = DhwTankProperties {
        heat_capacity_in_joule_per_kelvin: water_mass_in_storage_in_kg * hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K,
        loss_coefficient_in_watt_per_kelvin: config.heat_transfer_coefficient_in_watt_per_m2_per_kelvin
            * storage_surface_in_m2,
        tap_temperature_in_celsius,
        mains_water_temperature_in_celsius: configuration::FRESHWATER_TEMPERATURE,
        seconds_per_timestep,
    };
    hydronics::check_constants(
        tank.loss_coefficient_in_watt_per_kelvin,
        tank.seconds_per_timestep,
        tank.heat_capacity_in_joule_per_kelvin,
    )?;
    Ok(tank)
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

/// `SimpleDHWStorage.refuse_a_tank_without_water`: refuse a tank whose volume gives it no water to heat.
///
/// # Errors
/// A `ValueError` refusal naming the water mass and the configuration field to correct.
fn refuse_a_tank_without_water(water_mass_in_kg: f64, component_name: &str) -> Result<(), Refusal> {
    if water_mass_in_kg <= 0.0 {
        return Err(Refusal::value_error(format!(
            "The DHW water storage {component_name} holds {} kg of water; a water storage needs a positive \
             volume_heating_water_storage_in_liter.",
            py_float_repr(water_mass_in_kg)
        )));
    }
    Ok(())
}

/// `SimpleWaterStorage.SURROUNDING_TEMPERATURE_INPUT_BY_LOCATION`: the temperature input a location's tank reads.
///
/// `add_surrounding_temperature_inputs` declares all three inputs and returns this one by the location, so the
/// constructor needs no hand-written name from the hand-over.
pub fn surrounding_temperature_input(installation_location: InstallationLocation) -> &'static str {
    match installation_location {
        InstallationLocation::HeatedZone => INDOOR_AIR_TEMPERATURE_IN_CELSIUS,
        InstallationLocation::UnheatedSpace => UNHEATED_CELLAR_TEMPERATURE_IN_CELSIUS,
        InstallationLocation::Outdoors => OUTSIDE_AIR_TEMPERATURE_IN_CELSIUS,
    }
}

/// `SimpleDHWStorage.i_prepare_simulation`: refuse a secondary charging coil wired by half.
///
/// Python reads `src_object_name` of the coil's mass-flow and supply-temperature inputs; a whole component's
/// interface carries which inputs are connected instead. Both wired is a circuit, neither wired is no circuit.
///
/// # Errors
/// A `CoilWiredByHalfError` refusal naming the wired and the unwired input.
fn refuse_a_coil_wired_by_half(inputs: &DhwStorageInputs, component_name: &str) -> Result<(), Refusal> {
    let mass_flow = inputs.water_mass_flow_rate_secondary_heat_generator_input;
    let temperature = inputs.water_temperature_secondary_heat_generator_input;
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

/// The hot-water tank component: its construction from the interface and everything `i_simulate`, `i_save_state`
/// and `i_restore_state` read and write.
#[derive(Debug, Clone)]
pub struct DhwStorageTwin {
    /// The tank's constants, derived once from the configuration and the run's step length.
    tank: DhwTankProperties,
    /// `self.seconds_per_timestep`: the step length the demand and the published powers use, in s.
    seconds_per_timestep: f64,
    /// Where the tank stands, which decides the output the standby loss goes to.
    installation_location: InstallationLocation,
    /// The state between steps and the copy saved at the start of the step, which every pass restores.
    state: Memento<DhwTankState>,
    /// The component's inputs, bound to their positions.
    inputs: DhwStorageInputs,
    /// The component's outputs, bound to their positions.
    outputs: DhwStorageOutputs,
    /// The one of the three surrounding-temperature inputs the installation location picks.
    surrounding_temperature_input: InputPort,
}

/// `SimpleDHWStorage`'s post-processing methods (bead 4fhq.37.3). The Python class does not declare
/// `MODELS_NO_DEVICE`, so the tank reports its entries and its costs rather than taking the deviceless defaults;
/// [`crate::kpis`] holds the port of each method and of the two base-class functions its KPI method calls.
impl hisim_postprocessing::ComponentKpis for DhwStorageTwin {
    /// `get_component_kpi_entries`: the unmet-heat entries of every own column, then the standby-loss entry.
    ///
    /// # Errors
    /// None of Python's reads in this method refuses for a run's own columns.
    fn get_component_kpi_entries(
        &self,
        run: &hisim_postprocessing::ComponentRun<'_>,
    ) -> Result<Vec<hisim_postprocessing::KpiEntry>, Refusal> {
        crate::kpis::component_kpi_entries(run)
    }

    /// `get_cost_opex`: no energy cost, footprint or consumption of its own; maintenance from its CAPEX.
    ///
    /// # Errors
    /// The refusal of the capital costs, with Python's exception class.
    fn get_cost_opex(
        &self,
        run: &hisim_postprocessing::ComponentRun<'_>,
    ) -> Result<hisim_postprocessing::OpexCostDataClass, Refusal> {
        crate::kpis::cost_opex::<Self>(run)
    }

    /// `get_cost_capex`: the cylinder priced per litre through the shared CAPEX helper.
    ///
    /// # Errors
    /// The `ValueError` or `KeyError` refusal of the shared CAPEX helper, or of an unreadable volume field.
    fn get_cost_capex(
        config: &mut Fields,
        parameters: &SimulationParameters,
    ) -> Result<hisim_postprocessing::CapexCostDataClass, Refusal> {
        crate::kpis::cost_capex(config, parameters)
    }
}

impl Component for DhwStorageTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let config = SimpleDHWStorageConfig::from_fields(&handover.config)?;
        let parameters = handover.parameters()?;
        let seconds_per_timestep = parameters.seconds_per_timestep as f64;
        let tank = build(&config, seconds_per_timestep, &handover.component_name)?;
        let initial = DhwTankState { temperature_at_start_of_step_in_celsius: INITIAL_TEMPERATURE_IN_CELSIUS };
        let inputs = DhwStorageInputs::bind(handover)?;
        let surrounding_temperature_input =
            inputs.surrounding_temperature_input(surrounding_temperature_input(config.installation_location))?;
        let outputs = DhwStorageOutputs::bind(handover)?;
        refuse_a_coil_wired_by_half(&inputs, &handover.component_name)?;
        Ok(Self {
            tank,
            seconds_per_timestep,
            installation_location: config.installation_location,
            state: Memento::from_initial_state(initial),
            inputs,
            outputs,
            surrounding_temperature_input,
        })
    }

    fn simulate(&mut self, _step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        let primary_mass_flow = self.inputs.water_mass_flow_rate_heat_generator_input.value(inputs);
        let secondary_mass_flow = self.inputs.water_mass_flow_rate_secondary_heat_generator_input.value(inputs);
        outputs.set(self.outputs.water_mass_flow_rate_to_heat_generator, primary_mass_flow);
        outputs.set(self.outputs.water_mass_flow_rate_to_secondary_heat_generator, secondary_mass_flow);

        let demand_in_kg_per_second = self.inputs.water_consumption.value(inputs)
            * hydronics::WATER_DENSITY_KG_PER_LITER
            / self.seconds_per_timestep;
        let conditions = TankStepConditions {
            start_temperature_in_celsius: self.state.current.temperature_at_start_of_step_in_celsius,
            generator_inflows: [
                (primary_mass_flow, self.inputs.water_temperature_heat_generator_input.value(inputs)),
                (secondary_mass_flow, self.inputs.water_temperature_secondary_heat_generator_input.value(inputs)),
            ],
            demand_in_kg_per_second,
            surrounding_temperature_in_celsius: self.surrounding_temperature_input.value(inputs),
        };
        let tank_step = solve_tank_step(&conditions, &self.tank)?;
        self.publish_tank_step(outputs, &conditions, &tank_step)?;
        self.state.current.temperature_at_start_of_step_in_celsius = tank_step.node.t_end_c;
        Ok(())
    }

    fn save_state(&mut self) {
        self.state.save();
    }

    fn restore_state(&mut self) {
        self.state.restore();
    }

    fn get_state(&self) -> Vec<(String, StateValue)> {
        let mut entries = Vec::with_capacity(2 * DhwTankState::FIELDS.len());
        self.state.push_entries(&mut entries);
        entries
    }

    fn set_state(&mut self, path: &str, value: &StateValue) -> Result<(), Refusal> {
        self.state.set(path, value)?;
        Ok(())
    }

    /// `SimpleDHWStorage.__init__`'s declaration, from the realized configuration and the run's parameters alone.
    ///
    /// # Errors
    /// The refusals of Python's `__init__`: an unresolved sized field, an unknown location spelling, a tank without
    /// water, or a loss coefficient, step length or heat capacity the tank's node step cannot integrate with.
    fn declare(config: &Fields, parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
        crate::declaration::declare(config, parameters)
    }
}

impl DhwStorageTwin {
    /// `SimpleDHWStorage.publish_tank_step`: publish the tank's temperatures and every heat of one step.
    ///
    /// The coils' heats are the node's inflow heats, the tap's is the refill's heat with its sign turned. The
    /// demand's heat is `m_d c (T_tap - T_mains) dt`, computed as a circuit whose supply is the tap temperature,
    /// so a negative draw is refused by `circuit_power_w` where Python refuses it too.
    ///
    /// # Errors
    /// A `NegativeMassFlowError` refusal for a negative demand, or a `ValueError` refusal if the node step books
    /// anything but its three inflows.
    fn publish_tank_step(
        &self,
        outputs: &mut Outputs,
        conditions: &TankStepConditions,
        tank_step: &DhwTankStep,
    ) -> Result<(), Refusal> {
        let node = &tank_step.node;
        let &[heat_primary_in_joule, heat_secondary_in_joule, heat_refill_in_joule] =
            node.heat_in_j_per_inflow.as_slice()
        else {
            return Err(Refusal::value_error(format!(
                "The tank's node step booked {} inflow heats, not the three of its coils and mains refill.",
                node.heat_in_j_per_inflow.len()
            )));
        };
        let heat_tap_in_joule = -heat_refill_in_joule;
        let dt_in_seconds = self.seconds_per_timestep;
        let joules_per_watt_hour = hydronics::JOULES_PER_WATT_HOUR;
        let heat_capacity_in_joule_per_kelvin = self.tank.heat_capacity_in_joule_per_kelvin;
        let demand_heat_in_joule = hydronics::circuit_power_w(
            conditions.demand_in_kg_per_second,
            self.tank.tap_temperature_in_celsius,
            self.tank.mains_water_temperature_in_celsius,
        )? * dt_in_seconds;
        let primary = conditions.generator_inflows[0];
        let secondary = conditions.generator_inflows[1];
        let ports = self.outputs;

        outputs.set(ports.water_temperature_to_heat_generator, node.t_mean_c);
        outputs.set(ports.water_temperature_secondary_heat_generator_output, node.t_mean_c);
        outputs.set(ports.water_temperature_from_heat_generator, primary.1);
        outputs.set(ports.water_temperature_from_secondary_heat_generator, secondary.1);
        outputs.set(ports.water_temperature_at_start_of_step, conditions.start_temperature_in_celsius);
        outputs.set(ports.water_temperature_at_end_of_step_in_celsius, node.t_end_c);
        outputs.set(ports.temperature_loss, node.loss_j / heat_capacity_in_joule_per_kelvin);
        outputs.set(
            ports.thermal_energy_in_storage,
            heat_capacity_in_joule_per_kelvin * node.t_end_c / joules_per_watt_hour,
        );
        outputs.set(ports.thermal_energy_from_heat_generator, heat_primary_in_joule / joules_per_watt_hour);
        outputs.set(ports.thermal_energy_from_secondary_heat_generator, heat_secondary_in_joule / joules_per_watt_hour);
        outputs.set(ports.thermal_energy_dhw, heat_tap_in_joule / joules_per_watt_hour);
        outputs.set(
            ports.thermal_energy_unmet_dhw_in_watt_hour,
            tank_step.unmet_fraction * demand_heat_in_joule / joules_per_watt_hour,
        );
        outputs.set(
            ports.thermal_energy_increase_in_storage,
            heat_capacity_in_joule_per_kelvin * (node.t_end_c - conditions.start_temperature_in_celsius)
                / joules_per_watt_hour,
        );
        self.publish_surroundings(outputs, conditions.surrounding_temperature_in_celsius, node.loss_j / dt_in_seconds);
        outputs.set(ports.thermal_power_dhw, heat_tap_in_joule / dt_in_seconds);
        outputs.set(ports.thermal_power_from_heat_generator, heat_primary_in_joule / dt_in_seconds);
        outputs.set(ports.thermal_power_from_secondary_heat_generator, heat_secondary_in_joule / dt_in_seconds);
        outputs.set(ports.water_mass_flow_rate_dhw_output, conditions.demand_in_kg_per_second);
        outputs.set(
            ports.hot_water_mass_flow_rate_from_storage_in_kg_per_second,
            tank_step.hot_water_mass_flow_in_kg_per_second,
        );
        Ok(())
    }

    /// `SimpleWaterStorage.publish_surroundings`: publish the picked surrounding temperature, in °C, and the standby
    /// loss, in W, on the output of the tank's location, with 0 on the other one.
    fn publish_surroundings(
        &self,
        outputs: &mut Outputs,
        surrounding_temperature_in_celsius: f64,
        standby_heat_loss_in_watt: f64,
    ) {
        let ports = self.outputs;
        outputs.set(ports.surrounding_temperature_output, surrounding_temperature_in_celsius);
        if self.installation_location.releases_into_heated_zone() {
            outputs.set(ports.heat_to_heated_zone, standby_heat_loss_in_watt);
            outputs.set(ports.heat_loss, 0.0);
        } else {
            outputs.set(ports.heat_to_heated_zone, 0.0);
            outputs.set(ports.heat_loss, standby_heat_loss_in_watt);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use hisim_component::Outputs;
    use std::cell::RefCell;

    use crate::ports::{
        HEAT_LOSS_IN_WATT, HEAT_TO_HEATED_ZONE_IN_WATT, HOT_WATER_MASS_FLOW_RATE_FROM_STORAGE_IN_KG_PER_SECOND,
        STEP_MEAN_WATER_TEMPERATURE_TO_HEAT_GENERATOR_IN_CELSIUS, SURROUNDING_TEMPERATURE_IN_CELSIUS,
        THERMAL_ENERGY_CONSUMPTION_DHW, THERMAL_ENERGY_FROM_HEAT_GENERATOR,
        THERMAL_ENERGY_FROM_SECONDARY_HEAT_GENERATOR, THERMAL_POWER_CONSUMPTION_DHW, THERMAL_POWER_FROM_HEAT_GENERATOR,
        THERMAL_POWER_FROM_SECONDARY_HEAT_GENERATOR, WATER_CONSUMPTION, WATER_MASS_FLOW_RATE_FROM_HEAT_GENERATOR,
        WATER_MASS_FLOW_RATE_FROM_SECONDARY_HEAT_GENERATOR, WATER_MASS_FLOW_RATE_OF_DHW,
        WATER_TEMPERATURE_AT_END_OF_STEP_IN_CELSIUS, WATER_TEMPERATURE_FROM_SECONDARY_HEAT_GENERATOR,
    };

    /// A recorded whole hand-over of this component: a 250 l tank in an unheated cellar at 900 s.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// Water's density, in kg/l: Python states 992 kg/m³, so 250 l of water have a mass of 248 kg.
    const WATER_DENSITY_KG_PER_LITER: f64 = 0.992; // source: hisim/hydronics.py, hydronics.Water.DENSITY_KG_PER_LITER
    /// Water's specific heat, in J/(kg K), as Python's hydronics states it.
    const WATER_SPECIFIC_HEAT_J_PER_KG_K: f64 = 4180.0; // source: hisim/hydronics.py, hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K
    /// Joules in one watt hour, the divisor of every energy the component publishes.
    const JOULES_PER_WATT_HOUR: f64 = 3600.0; // source: 1 Wh = 3600 W s, hisim/hydronics.py's JOULES_PER_WATT_HOUR

    /// The valve request of the Python docstring: 0.05 kg/s at 40 °C, mains water at 10 °C.
    fn valve_request(t_tank_c: f64) -> MixingValveRequest {
        MixingValveRequest { t_tank_c, t_warm_c: 40.0, t_cold_c: 10.0, demand_kg_per_s: 0.05 }
    }

    /// The surface of a cylinder four radii high, worked out from its geometry: `V = 4 pi r³` gives `r`, the
    /// lateral surface `2 pi r (4 r)` and the two faces `2 pi r²` add up to `10 pi r²`, in m².
    fn cylinder_surface_law(volume_in_liter: f64) -> f64 {
        let radius_in_m = (volume_in_liter * 1e-3 / (4.0 * PI)).powf(1.0 / 3.0); // source: 1 l = 1e-3 m3 and h = 4 r in SimpleWaterStorage.calculate_surface_area_of_storage
        10.0 * PI * radius_in_m.powf(2.0)
    }

    /// The example hand-over's shape, as JSON a test may change before it builds a component.
    fn example_json() -> serde_json::Value {
        serde_json::from_str(EXAMPLE).expect("a hand-over")
    }

    /// Parse a hand-over built from the example's shape.
    fn handover_of(json: &serde_json::Value) -> Handover {
        Handover::parse(&json.to_string()).expect("parses")
    }

    /// Build the whole component from a hand-over of the example's shape, changed by `change`.
    fn built_from(change: impl FnOnce(&mut serde_json::Value)) -> Result<DhwStorageTwin, Refusal> {
        let mut json = example_json();
        change(&mut json);
        let handover = handover_of(&json);
        DhwStorageTwin::from_handover(&handover)
    }

    /// The position of a named input in the hand-over.
    fn input_index(handover: &Handover, name: &str) -> usize {
        handover.input_names.iter().position(|candidate| candidate == name).expect("declared")
    }

    /// A step's inputs: every named input set to its value, all the others left at 0 kg/s or 0 °C.
    fn inputs_with(handover: &Handover, values: &[(&str, f64)]) -> Vec<f64> {
        let mut inputs = vec![0.0; handover.input_names.len()];
        for (name, value) in values {
            inputs[input_index(handover, name)] = *value;
        }
        inputs
    }

    /// A named output's value after a step.
    fn output_of(handover: &Handover, outputs: &Outputs, name: &str) -> f64 {
        let index = handover.output_names.iter().position(|candidate| candidate == name).expect("declared");
        outputs.values()[index].expect("set in every step")
    }

    /// Catches a valve that blends on the wrong side of the tap temperature, draws water from a tank at or below
    /// the mains temperature, or lets out more tank water than the household asks for. The three branches are
    /// checked at round temperatures, with the heat balance of the blended branch worked out from `m c ΔT`.
    #[test]
    fn mixing_valve_draw_follows_its_three_branches() {
        // A 70 °C tank blends 0.05 kg/s at 40 °C from 10 °C mains with 0.05 x 30 / 60 = 0.025 kg/s of tank
        // water. That water carries 0.025 x 4180 x 60 = 6270 W, exactly the demand's 0.05 x 4180 x 30 = 6270 W.
        let blended = mixing_valve_draw(&valve_request(70.0)).expect("a hot tank");
        assert_eq!(blended.hot_water_kg_per_s, 0.05 * 30.0 / 60.0);
        assert_eq!(blended.unmet_fraction, 0.0);
        assert_eq!(
            blended.hot_water_kg_per_s * WATER_SPECIFIC_HEAT_J_PER_KG_K * (70.0 - 10.0),
            0.05 * WATER_SPECIFIC_HEAT_J_PER_KG_K * (40.0 - 10.0),
        );
        // At 55 °C the same blend needs 0.05 x 30 / 45 kg/s of tank water.
        let blended_55 = mixing_valve_draw(&valve_request(55.0)).expect("a hot tank");
        assert_eq!(blended_55.hot_water_kg_per_s, 0.05 * 30.0 / 45.0);
        assert_eq!(blended_55.unmet_fraction, 0.0);

        // At the tap temperature the two branches meet: all of the demand passes unmixed, nothing is unmet.
        let at_tap = mixing_valve_draw(&valve_request(40.0)).expect("a tank at the tap temperature");
        assert_eq!(at_tap.hot_water_kg_per_s, 0.05);
        assert_eq!(at_tap.unmet_fraction, 0.0);

        // A 25 °C tank cannot reach 40 °C: all the demand passes, but (40 - 25) / (40 - 10) = 0.5 of its heat
        // is left unmet.
        let cool = mixing_valve_draw(&valve_request(25.0)).expect("a cool tank");
        assert_eq!(cool.hot_water_kg_per_s, 0.05);
        assert_eq!(cool.unmet_fraction, (40.0 - 25.0) / (40.0 - 10.0));

        // At and below the mains temperature nothing is drawn and all of the demand's heat is unmet.
        for t_tank_c in [10.0, 5.0, 0.0, -5.0] {
            let cold = mixing_valve_draw(&valve_request(t_tank_c)).expect("a cold tank");
            assert_eq!(cold.hot_water_kg_per_s, 0.0, "at {t_tank_c} °C");
            assert_eq!(cold.unmet_fraction, 1.0, "at {t_tank_c} °C");
        }

        // No branch lets out more water than the household asks for or an unmet share outside [0, 1].
        for t_tank_c in [15.0, 40.0, 55.0, 85.0] {
            let draw = mixing_valve_draw(&valve_request(t_tank_c)).expect("a draw");
            assert!((0.0..=0.05).contains(&draw.hot_water_kg_per_s), "at {t_tank_c} °C");
            assert!((0.0..=1.0).contains(&draw.unmet_fraction), "at {t_tank_c} °C");
        }
    }

    /// Catches a valve that "sanitizes" an infinity, a NaN, `-0.0` or a subnormal instead of taking the branch
    /// Python's comparisons take: none of them is refused, and each branch gives the law its comparisons name.
    #[test]
    fn mixing_valve_draw_edges_take_the_branch_pythons_comparisons_take() {
        let mut request = valve_request(f64::INFINITY);
        let draw = mixing_valve_draw(&request).expect("an infinite tank temperature is not refused");
        assert_eq!(draw.hot_water_kg_per_s, 0.0); // 0.05 x 30 / inf = 0: an infinitely hot tank needs no water
        assert_eq!(draw.unmet_fraction, 0.0);

        // Python's comparisons with a NaN are all false, so a NaN tank takes the last branch.
        for t_tank_c in [f64::NEG_INFINITY, f64::NAN] {
            let draw = mixing_valve_draw(&valve_request(t_tank_c)).expect("neither is refused");
            assert_eq!(draw.hot_water_kg_per_s, 0.0);
            assert_eq!(draw.unmet_fraction, 1.0);
        }

        request = valve_request(70.0);
        request.demand_kg_per_s = f64::INFINITY;
        let draw = mixing_valve_draw(&request).expect("an infinite demand is not refused");
        assert!(draw.hot_water_kg_per_s.is_infinite() && draw.hot_water_kg_per_s.is_sign_positive());
        assert_eq!(draw.unmet_fraction, 0.0);

        request.demand_kg_per_s = f64::NAN;
        let draw = mixing_valve_draw(&request).expect("a NaN demand is not below zero");
        assert!(draw.hot_water_kg_per_s.is_nan()); // the blend branch keeps the NaN
        assert_eq!(draw.unmet_fraction, 0.0);

        request.demand_kg_per_s = -0.0;
        let draw = mixing_valve_draw(&request).expect("negative zero is not below zero");
        assert_eq!(draw.hot_water_kg_per_s.to_bits(), (-0.0f64).to_bits()); // -0.0 x 30 / 60 keeps its sign
        assert_eq!(draw.unmet_fraction, 0.0);

        let subnormal = f64::from_bits(1); // the smallest positive subnormal
        request.demand_kg_per_s = subnormal;
        let draw = mixing_valve_draw(&request).expect("a subnormal demand is not negative");
        assert_eq!(draw.hot_water_kg_per_s, subnormal * 30.0 / 60.0); // left to right, this rounds to +0.0
        assert_eq!(draw.unmet_fraction, 0.0);

        // A NaN warm temperature is not refused either: `t_tank > NaN` is false and the middle branch gives
        // all of the demand with a NaN unmet fraction.
        request = MixingValveRequest { t_tank_c: 25.0, t_warm_c: f64::NAN, t_cold_c: 10.0, demand_kg_per_s: 0.05 };
        let draw = mixing_valve_draw(&request).expect("a NaN warm temperature is not refused");
        assert_eq!(draw.hot_water_kg_per_s, 0.05);
        assert!(draw.unmet_fraction.is_nan());
    }

    /// Catches a port that simplifies Python's `demand * span / (t_tank - t_cold)` into `demand * (span / ...)`.
    /// With 0.05 kg/s, a 30 K span and a 75 K tank-to-mains difference the two orders are one bit apart, so the
    /// test states Python's left-to-right order from round numbers rather than a recorded value.
    #[test]
    fn the_valve_blends_in_pythons_operation_order() {
        let request = MixingValveRequest { t_tank_c: 85.0, t_warm_c: 40.0, t_cold_c: 10.0, demand_kg_per_s: 0.05 };
        let draw = mixing_valve_draw(&request).expect("a hot tank");
        assert_eq!(draw.hot_water_kg_per_s.to_bits(), (0.05_f64 * 30.0 / 75.0).to_bits());
        assert_eq!(draw.hot_water_kg_per_s, 0.02); // 1.5 / 75, exactly
        assert_ne!(draw.hot_water_kg_per_s.to_bits(), (0.05_f64 * (30.0 / 75.0)).to_bits());
    }

    /// Catches a valve whose two refusals lose Python's exception classes or the part of their messages a caller
    /// reads: the two temperatures at fault, or the demand that was negative.
    #[test]
    fn mixing_valve_draw_refuses_a_reversed_temperature_order_and_a_negative_demand() {
        for (t_warm_c, t_cold_c, at_fault) in
            [(10.0, 10.0, "t_warm_c=10.0, t_cold_c=10.0."), (30.0, 40.0, "t_warm_c=30.0, t_cold_c=40.0.")]
        {
            let request = MixingValveRequest { t_tank_c: 50.0, t_warm_c, t_cold_c, demand_kg_per_s: 0.05 };
            let error = mixing_valve_draw(&request).expect_err("warm is not above cold");
            assert_eq!(error.class_name, "ValveTemperatureOrderError");
            assert_eq!(
                error.message,
                format!("A mixing valve's warm temperature must be above its cold one, got {at_fault}")
            );
        }
        let mut request = valve_request(50.0);
        request.demand_kg_per_s = -0.1;
        let error = mixing_valve_draw(&request).expect_err("a negative demand");
        assert_eq!(error.class_name, "NegativeDemandError");
        assert_eq!(error.message, "demand_kg_per_s must be >= 0, got -0.1.");
    }

    /// Catches a solve that evaluates only one end, or checks the high end first: when both ends of a bracket
    /// already satisfy the tolerance, Python evaluates low before high and returns the low end's result.
    #[test]
    fn the_fixed_point_solve_evaluates_both_ends_and_returns_the_low_one_first() {
        let evaluations = RefCell::new(Vec::new());
        let result = solve_bracketed_fixed_point(
            |assumed_c| {
                evaluations.borrow_mut().push(assumed_c);
                Ok(assumed_c)
            },
            |value: &f64| *value,
            &FixedPointRequest { low_c: 0.0, high_c: 10.0, tolerance_k: 1e-10, maximum_evaluations: 200 },
        )
        .expect("the identity map has a fixed point at every end");
        assert_eq!(result, 0.0);
        assert_eq!(*evaluations.borrow(), vec![0.0, 10.0]);
    }

    /// Catches a solve that returns its low end unconditionally: when only the high end qualifies, its evaluation
    /// is returned, still after both ends were evaluated low before high.
    #[test]
    fn the_fixed_point_solve_returns_the_high_end_when_only_it_qualifies() {
        let evaluations = RefCell::new(Vec::new());
        let result = solve_bracketed_fixed_point(
            |assumed_c| {
                evaluations.borrow_mut().push(assumed_c);
                Ok(assumed_c)
            },
            |_value: &f64| 100.0,
            &FixedPointRequest { low_c: 0.0, high_c: 10.0, tolerance_k: 1e-10, maximum_evaluations: 200 },
        )
        .expect("the high end qualifies");
        assert_eq!(result, 10.0);
        assert_eq!(*evaluations.borrow(), vec![0.0, 10.0]);
    }

    /// Catches a solve out of evaluations that returns a guess instead of Python's refusal with its class, the
    /// spent budget and the bracket it was left with.
    #[test]
    fn the_fixed_point_solve_refuses_when_its_evaluation_budget_is_empty() {
        let error = solve_bracketed_fixed_point(
            Ok::<f64, Refusal>,
            |_value: &f64| 5.0,
            &FixedPointRequest { low_c: 0.0, high_c: 10.0, tolerance_k: 1e-10, maximum_evaluations: 0 },
        )
        .expect_err("no evaluation inside the bracket");
        assert_eq!(error.class_name, "FixedPointNotFoundError");
        assert_eq!(error.message, "The fixed point did not converge within 0 evaluations (bracket 0.0 to 10.0 °C).");
    }

    /// Catches a solve that swallows or replaces an evaluation's refusal: Python's exception class and the part
    /// of its message a caller reads must reach the caller of the solve.
    #[test]
    fn the_fixed_point_solve_returns_an_evaluations_refusal_unchanged() {
        let error = solve_bracketed_fixed_point(
            |assumed_c| {
                if assumed_c == 10.0 {
                    Err(Refusal::new("NegativeMassFlowError", "mass_flow_kg_per_s must be >= 0 kg/s, got -0.1."))
                } else {
                    Ok(assumed_c)
                }
            },
            |value: &f64| *value,
            &FixedPointRequest { low_c: 0.0, high_c: 10.0, tolerance_k: 1e-10, maximum_evaluations: 200 },
        )
        .expect_err("the high end refuses");
        assert_eq!(error.class_name, "NegativeMassFlowError");
        assert!(error.message.contains("mass_flow_kg_per_s must be >= 0 kg/s"), "{error}");
    }

    /// Catches a solve that drops the Illinois halving of the residual at the end that did not move. A cubic
    /// residual with its fixed point at 8 °C keeps the high end moving, so after two high moves the low residual
    /// must be halved; that halving is what converges the solve in far fewer than its 200 evaluations. The
    /// assumed temperatures are worked out here from the false-position law and round residuals, not recorded.
    #[test]
    fn the_illinois_solve_halves_the_stalled_end_residual() {
        fn image_c(assumed_c: &f64) -> f64 {
            let distance = *assumed_c - 8.0;
            *assumed_c - distance * distance * distance / 1000.0
        }
        fn residual_k(assumed_c: f64) -> f64 {
            image_c(&assumed_c) - assumed_c
        }
        fn false_position(low_c: f64, high_c: f64, low_r: f64, high_r: f64) -> f64 {
            (low_c * high_r - high_c * low_r) / (high_r - low_r)
        }

        let evaluations = RefCell::new(Vec::new());
        let result = solve_bracketed_fixed_point(
            |assumed_c| {
                evaluations.borrow_mut().push(assumed_c);
                Ok(assumed_c)
            },
            image_c,
            &FixedPointRequest { low_c: 0.0, high_c: 10.0, tolerance_k: 1e-10, maximum_evaluations: 200 },
        )
        .expect("the Illinois solve converges");
        let evaluations = evaluations.borrow();

        // Both ends are evaluated first. Their residuals are 8³ / 1000 = 0.512 K and -2³ / 1000 = -0.008 K,
        // so neither end qualifies and the first interior point is false position, 5.12 / 0.52 °C.
        assert_eq!(evaluations[0], 0.0);
        assert_eq!(evaluations[1], 10.0);
        let low_r = residual_k(0.0);
        let high_r = residual_k(10.0);
        assert!((low_r - 512.0 / 1000.0).abs() < 1e-12, "{low_r}");
        assert!((high_r + 8.0 / 1000.0).abs() < 1e-12, "{high_r}");
        let first = false_position(0.0, 10.0, low_r, high_r);
        assert!((first - 5.12 / 0.52).abs() < 1e-9, "{first}");
        assert_eq!(evaluations[2].to_bits(), first.to_bits());

        // The residual at the first point is negative, so the high end moves. A second high move halves the
        // stalled low residual: the third interior point follows from 0.512 / 2 K, not from 0.512 K.
        let second = false_position(0.0, evaluations[2], low_r, residual_k(evaluations[2]));
        assert_eq!(evaluations[3].to_bits(), second.to_bits());
        let halved = false_position(0.0, evaluations[3], low_r / 2.0, residual_k(evaluations[3]));
        let unhalved = false_position(0.0, evaluations[3], low_r, residual_k(evaluations[3]));
        assert_ne!(halved.to_bits(), unhalved.to_bits(), "the halving must move the next assumed temperature");
        assert_eq!(evaluations[4].to_bits(), halved.to_bits());

        // The solve returns an evaluation within the tolerance, well before spending its budget; every interior
        // point stays above the fixed point and the high end moves down towards it.
        assert!(residual_k(result).abs() <= 1e-10, "residual at {result}");
        assert!(evaluations.len() < 40, "without halving the solve exhausts its budget");
        assert!(evaluations[2..].iter().all(|value| *value > 8.0 && *value < 10.0), "{evaluations:?}");
        assert!(evaluations[2..].windows(2).all(|pair| pair[0] > pair[1]), "{evaluations:?}");
    }

    /// Catches a solve that accepts only a zero residual: Python also returns an evaluation once the bracket has
    /// shrunk to within the tolerance, so a residual that jumps from +1 K to -1 K at 5 °C still converges.
    #[test]
    fn the_fixed_point_solve_accepts_a_bracket_within_tolerance() {
        fn image_c(assumed_c: &f64) -> f64 {
            if *assumed_c < 5.0 {
                *assumed_c + 1.0
            } else {
                *assumed_c - 1.0
            }
        }

        let tolerance_k = 1e-3;
        let evaluations = RefCell::new(Vec::new());
        let result = solve_bracketed_fixed_point(
            |assumed_c| {
                evaluations.borrow_mut().push(assumed_c);
                Ok(assumed_c)
            },
            image_c,
            &FixedPointRequest { low_c: 0.0, high_c: 10.0, tolerance_k, maximum_evaluations: 200 },
        )
        .expect("a bracket that shrinks to the tolerance");
        // Every bracket straddles the jump at 5 °C, so a bracket within the tolerance puts the returned point
        // within the tolerance of 5 °C even though its residual is still a whole kelvin.
        assert!((result - 5.0).abs() <= tolerance_k, "{result}");
        assert_eq!((image_c(&result) - result).abs(), 1.0);
        assert!(evaluations.borrow().len() < 200, "the bracket closes before the budget is spent");
    }

    /// Catches a bracket that includes a coil's supply temperature when its flow is zero, or that uses Rust's
    /// NaN-handling min/max instead of Python's: a NaN or a tie later in the list keeps the first value.
    #[test]
    fn a_temperature_range_leaves_out_inflows_without_flow_and_keeps_pythons_ties() {
        let range = TemperatureRange::of_node(50.0, &[(0.2, 70.0), (0.0, 200.0), (0.03, 5.0)], &[10.0, 20.0]);
        assert_eq!(range.low_c, 5.0); // the flowing 5 °C coil, below the 10 °C mains
        assert_eq!(range.high_c, 70.0); // the flowing 70 °C coil; the 200 °C coil brings no water

        let range = TemperatureRange::of_node(20.0, &[(0.1, f64::NAN)], &[10.0]);
        assert_eq!(range.low_c, 10.0); // Python's min/max skip a NaN that comes later
        assert_eq!(range.high_c, 20.0);

        let range = TemperatureRange::of_node(-0.0, &[], &[0.0]);
        assert_eq!(range.low_c.to_bits(), (-0.0f64).to_bits()); // a tie keeps the first value, signs included
        assert_eq!(range.high_c.to_bits(), (-0.0f64).to_bits());

        let range = TemperatureRange::of_node(20.0, &[(0.1, f64::INFINITY), (0.1, f64::NEG_INFINITY)], &[]);
        assert_eq!(range.low_c, f64::NEG_INFINITY);
        assert_eq!(range.high_c, f64::INFINITY);

        let range = TemperatureRange::of_node(f64::NAN, &[], &[10.0]);
        assert!(range.low_c.is_nan() && range.high_c.is_nan(), "a NaN first stays the first value");
    }

    /// Catches a step that solves the tap valve without a demand, or books a draw or an unmet share on the
    /// no-demand branch. With zero, negative-zero or negative demand the node step has just the coils and an
    /// idle refill, and the coil's heat `m c (T_supply - T_mean) dt` less the standby loss is the heat the tank
    /// gains, `C (T_end - T0)`.
    #[test]
    fn solve_tank_step_without_a_positive_demand_takes_one_node_step() {
        let tank = DhwTankProperties {
            heat_capacity_in_joule_per_kelvin: 248.0 * WATER_SPECIFIC_HEAT_J_PER_KG_K, // 250 l x 0.992 kg/l = 248 kg
            loss_coefficient_in_watt_per_kelvin: 1.0,
            tap_temperature_in_celsius: 40.0,
            mains_water_temperature_in_celsius: 10.0,
            seconds_per_timestep: 900.0,
        };
        for demand_in_kg_per_second in [0.0, -0.0, -0.01] {
            let conditions = TankStepConditions {
                start_temperature_in_celsius: 50.0,
                generator_inflows: [(0.2, 70.0), (0.0, 0.0)],
                demand_in_kg_per_second,
                surrounding_temperature_in_celsius: 50.0,
            };
            let step = solve_tank_step(&conditions, &tank).expect("a node step");
            assert_eq!(step.hot_water_mass_flow_in_kg_per_second, 0.0, "{demand_in_kg_per_second} kg/s");
            assert_eq!(step.unmet_fraction, 0.0, "{demand_in_kg_per_second} kg/s");
            assert_eq!(step.node.heat_in_j_per_inflow.len(), 3);
            assert_eq!(step.node.heat_in_j_per_inflow[2], 0.0, "the idle mains refill brings no heat");
            assert_eq!(step.node.heat_in_j_per_inflow[1], 0.0, "the idle secondary coil brings no heat");
            let coil_heat_in_joule = 0.2 * WATER_SPECIFIC_HEAT_J_PER_KG_K * (70.0 - step.node.t_mean_c) * 900.0;
            assert_eq!(step.node.heat_in_j_per_inflow[0], coil_heat_in_joule);
            let increase_in_joule =
                tank.heat_capacity_in_joule_per_kelvin * (step.node.t_end_c - conditions.start_temperature_in_celsius);
            let balance_in_joule = coil_heat_in_joule - step.node.loss_j;
            assert!(
                (balance_in_joule - increase_in_joule).abs() <= 1e-9 * balance_in_joule.abs(),
                "{balance_in_joule} J in, {increase_in_joule} J stored"
            );
            assert!(step.node.t_mean_c > 50.0 && step.node.t_mean_c < 70.0, "a 70 °C coil warms a 50 °C tank");
        }
    }

    /// Catches a step that solves the valve on the start temperature rather than on its own step mean: at the
    /// fixed point, the hot water the step books is what the valve draws at that mean, and the heat it carries,
    /// `m_hot c (T_mean - T_mains)`, is the demand's `m_d c (T_tap - T_mains)` = 6270 W.
    #[test]
    fn the_tank_step_solves_the_valve_on_its_own_step_mean() {
        let tank = DhwTankProperties {
            heat_capacity_in_joule_per_kelvin: 248.0 * WATER_SPECIFIC_HEAT_J_PER_KG_K,
            loss_coefficient_in_watt_per_kelvin: 0.0,
            tap_temperature_in_celsius: 40.0,
            mains_water_temperature_in_celsius: 10.0,
            seconds_per_timestep: 900.0,
        };
        let demand_in_kg_per_second = 0.05;
        let conditions = TankStepConditions {
            start_temperature_in_celsius: 50.0,
            generator_inflows: [(0.0, 0.0), (0.0, 0.0)],
            demand_in_kg_per_second,
            surrounding_temperature_in_celsius: 50.0,
        };
        let step = solve_tank_step(&conditions, &tank).expect("a solved step");
        let draw = mixing_valve_draw(&MixingValveRequest {
            t_tank_c: step.node.t_mean_c,
            t_warm_c: tank.tap_temperature_in_celsius,
            t_cold_c: tank.mains_water_temperature_in_celsius,
            demand_kg_per_s: demand_in_kg_per_second,
        })
        .expect("a tank above the tap temperature");
        assert!(
            (step.hot_water_mass_flow_in_kg_per_second - draw.hot_water_kg_per_s).abs() < 1e-9,
            "the valve is solved on the step mean"
        );
        assert_eq!(step.unmet_fraction, 0.0);
        let demand_heat_in_watt = demand_in_kg_per_second * WATER_SPECIFIC_HEAT_J_PER_KG_K * (40.0 - 10.0);
        assert_eq!(demand_heat_in_watt, 6270.0); // 0.05 x 4180 x 30
        let drawn_heat_in_watt = step.hot_water_mass_flow_in_kg_per_second
            * WATER_SPECIFIC_HEAT_J_PER_KG_K
            * (step.node.t_mean_c - tank.mains_water_temperature_in_celsius);
        assert!((drawn_heat_in_watt - demand_heat_in_watt).abs() < 1e-6, "{drawn_heat_in_watt} W");
        assert!(step.node.t_mean_c > 40.0 && step.node.t_mean_c < 50.0, "the draw cools the tank");
    }

    /// Catches a cylinder surface that is not the one Python builds: a cylinder four radii high has a lateral
    /// surface of `8 pi r²` and two faces of `pi r²`, so `A = 10 pi r²` with `r = (V / (4 pi))^(1/3)`; eight
    /// times the volume gives four times the surface. The last bit of the power is the harness's case.
    #[test]
    fn the_cylinder_surface_follows_the_cylinder_law() {
        for volume_in_liter in [250.0, 500.0, 150.0, 1000.0] {
            let surface_in_m2 = calculate_surface_area_of_storage(volume_in_liter);
            let expected_in_m2 = cylinder_surface_law(volume_in_liter);
            assert!(
                (surface_in_m2 - expected_in_m2).abs() <= 1e-9 * expected_in_m2,
                "{volume_in_liter} l: {surface_in_m2} m2, law gives {expected_in_m2} m2"
            );
        }
        // A is proportional to V^(2/3): 8 x 250 l has 4 x the surface of 250 l.
        let small = calculate_surface_area_of_storage(250.0);
        let large = calculate_surface_area_of_storage(8.0 * 250.0);
        assert!((large - 4.0 * small).abs() <= 1e-9 * large, "{large} m2 is four times {small} m2");
        assert_eq!(calculate_surface_area_of_storage(0.0), 0.0);
    }

    /// Catches a constructor that uses the wrong density, specific heat, cylinder geometry, tap temperature or
    /// step length, or picks the wrong surrounding input: every constant is checked against the law Python's
    /// `build` states, from round configuration values. Bit-level agreement with Python is the harness's case.
    #[test]
    fn the_constructor_derives_the_tank_constants_from_their_laws() {
        for (volume, coefficient, seconds, location, picked) in [
            (250.0, 0.36, 900, InstallationLocation::UnheatedSpace.value(), UNHEATED_CELLAR_TEMPERATURE_IN_CELSIUS),
            (500.0, 0.9, 60, InstallationLocation::HeatedZone.value(), INDOOR_AIR_TEMPERATURE_IN_CELSIUS),
            (150.0, 2.0, 900, InstallationLocation::Outdoors.value(), OUTSIDE_AIR_TEMPERATURE_IN_CELSIUS),
            (1000.0, 2.0, 900, InstallationLocation::HeatedZone.name(), INDOOR_AIR_TEMPERATURE_IN_CELSIUS),
        ] {
            let handover = handover_of(&{
                let mut json = example_json();
                json["config"][VOLUME_FIELD] = serde_json::json!(volume);
                json["config"][HEAT_TRANSFER_FIELD] = serde_json::json!(coefficient);
                json["config"][LOCATION_FIELD] = serde_json::json!(location);
                json["simulation_parameters"]["seconds_per_timestep"] = serde_json::json!(seconds);
                json
            });
            let twin = DhwStorageTwin::from_handover(&handover).expect("builds");

            // C = M c, with M = 0.992 kg/l x V: the 250 l tank holds 248 kg and C = 248 x 4180 = 1 036 640 J/K.
            let water_mass_in_kg = WATER_DENSITY_KG_PER_LITER * volume;
            assert_eq!(
                twin.tank.heat_capacity_in_joule_per_kelvin,
                water_mass_in_kg * WATER_SPECIFIC_HEAT_J_PER_KG_K,
                "C of {volume} l"
            );
            // UA = U x A, with A the cylinder's surface from its geometry law.
            let surface_in_m2 = cylinder_surface_law(volume);
            let expected_ua = coefficient * surface_in_m2;
            assert!(
                (twin.tank.loss_coefficient_in_watt_per_kelvin - expected_ua).abs() <= 1e-9 * expected_ua,
                "UA of {volume} l"
            );
            // The tap is 45 °C less the 5 K approach difference; the mains water is at 10 °C.
            assert_eq!(twin.tank.tap_temperature_in_celsius, 45.0 - 5.0); // source: hisim/components/configuration.py, HouseholdWarmWaterDemandConfig
            assert_eq!(twin.tank.mains_water_temperature_in_celsius, 10.0); // source: hisim/components/configuration.py, HouseholdWarmWaterDemandConfig
            assert_eq!(twin.tank.seconds_per_timestep, seconds as f64, "dt of {volume} l");
            assert_eq!(twin.seconds_per_timestep, seconds as f64, "self.seconds_per_timestep");
            assert_eq!(twin.surrounding_temperature_input.name, picked, "surroundings of {location}");
            assert_eq!(twin.get_state()[0].1, StateValue::Float(INITIAL_TEMPERATURE_IN_CELSIUS));
        }
    }

    /// Catches tank constants that do not scale as their laws say: twice the volume is twice the heat capacity
    /// and 2^(2/3) times the surface (so the loss coefficient), twice the heat transfer coefficient is twice the
    /// loss coefficient, and the step length stays the run's.
    #[test]
    fn the_tank_constants_scale_with_volume_and_heat_transfer_coefficient() {
        let build = |volume: f64, coefficient: f64| {
            let handover = handover_of(&{
                let mut json = example_json();
                json["config"][VOLUME_FIELD] = serde_json::json!(volume);
                json["config"][HEAT_TRANSFER_FIELD] = serde_json::json!(coefficient);
                json
            });
            DhwStorageTwin::from_handover(&handover).expect("builds")
        };
        let small = build(250.0, 0.36);
        let double_volume = build(500.0, 0.36);
        let double_coefficient = build(250.0, 0.72);
        assert_eq!(
            double_volume.tank.heat_capacity_in_joule_per_kelvin,
            2.0 * small.tank.heat_capacity_in_joule_per_kelvin
        );
        assert_eq!(
            double_coefficient.tank.loss_coefficient_in_watt_per_kelvin,
            2.0 * small.tank.loss_coefficient_in_watt_per_kelvin
        );
        let surface_growth = 2.0_f64.powf(2.0 / 3.0);
        let expected_ua = surface_growth * small.tank.loss_coefficient_in_watt_per_kelvin;
        assert!(
            (double_volume.tank.loss_coefficient_in_watt_per_kelvin - expected_ua).abs() <= 1e-9 * expected_ua,
            "a tank of twice the volume has 2^(2/3) times the surface"
        );
        assert_eq!(
            double_coefficient.tank.heat_capacity_in_joule_per_kelvin,
            small.tank.heat_capacity_in_joule_per_kelvin
        );
        assert_eq!(double_volume.tank.seconds_per_timestep, 900.0);
    }

    /// Catches a location that picks the wrong surrounding input or sends the standby loss to the wrong output:
    /// the other output stays 0, and the loss on the picked output is `UA (T_mean - T_surroundings)` in W.
    #[test]
    fn the_surrounding_temperature_and_the_loss_follow_the_installation_location() {
        let cases: &[(InstallationLocation, &str, f64, bool)] = &[
            (InstallationLocation::HeatedZone, INDOOR_AIR_TEMPERATURE_IN_CELSIUS, 22.0, true),
            (InstallationLocation::UnheatedSpace, UNHEATED_CELLAR_TEMPERATURE_IN_CELSIUS, 9.0, false),
            (InstallationLocation::Outdoors, OUTSIDE_AIR_TEMPERATURE_IN_CELSIUS, -3.5, false),
        ];
        for &(location, input_name, picked_temperature, into_heated_zone) in cases {
            let mut json = example_json();
            json["config"][LOCATION_FIELD] = serde_json::json!(location.value());
            let handover = handover_of(&json);
            let mut twin = DhwStorageTwin::from_handover(&handover).expect("builds");
            assert_eq!(twin.surrounding_temperature_input.name, input_name, "{}", location.name());
            let inputs = inputs_with(
                &handover,
                &[
                    (INDOOR_AIR_TEMPERATURE_IN_CELSIUS, 22.0),
                    (UNHEATED_CELLAR_TEMPERATURE_IN_CELSIUS, 9.0),
                    (OUTSIDE_AIR_TEMPERATURE_IN_CELSIUS, -3.5),
                ],
            );
            let mut outputs = Outputs::new(handover.output_names.len());
            twin.simulate(Step { timestep: 0, force_convergence: false }, &inputs, &mut outputs).expect("a step");
            assert_eq!(
                output_of(&handover, &outputs, SURROUNDING_TEMPERATURE_IN_CELSIUS),
                picked_temperature,
                "{}",
                location.name()
            );
            let heat_to_heated_zone = output_of(&handover, &outputs, HEAT_TO_HEATED_ZONE_IN_WATT);
            let heat_loss = output_of(&handover, &outputs, HEAT_LOSS_IN_WATT);
            assert_eq!(into_heated_zone, location.releases_into_heated_zone(), "{}", location.name());
            if into_heated_zone {
                assert!(heat_to_heated_zone > 0.0, "{}", location.name());
                assert_eq!(heat_loss, 0.0, "{}", location.name());
            } else {
                assert_eq!(heat_to_heated_zone, 0.0, "{}", location.name());
                assert!(heat_loss > 0.0, "{}", location.name());
            }
            let step_mean = output_of(&handover, &outputs, STEP_MEAN_WATER_TEMPERATURE_TO_HEAT_GENERATOR_IN_CELSIUS);
            let expected_in_watt = twin.tank.loss_coefficient_in_watt_per_kelvin * (step_mean - picked_temperature);
            assert!(
                (heat_to_heated_zone + heat_loss - expected_in_watt).abs() <= 1e-9 * expected_in_watt.abs(),
                "{}: {heat_to_heated_zone} + {heat_loss} W, law gives {expected_in_watt} W",
                location.name()
            );
        }
    }

    /// Catches published energies and powers that disagree, or a tap heat that is not the valve's: each energy
    /// in Wh is its power in W times the step length in hours, and the demand's litres become a mass flow with
    /// water's density. A 900 s step is 0.25 h.
    #[test]
    fn the_published_energies_and_powers_follow_the_step_length_and_the_demand() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let mut twin = DhwStorageTwin::from_handover(&handover).expect("builds");
        let litres = 30.0;
        let inputs = inputs_with(&handover, &[(WATER_CONSUMPTION, litres)]);
        let mut outputs = Outputs::new(handover.output_names.len());
        twin.simulate(Step { timestep: 0, force_convergence: false }, &inputs, &mut outputs).expect("a step");
        let hours = 900.0 / 3600.0; // source: 1 h = 3600 s
        assert_eq!(hours, 0.25);
        for (energy_name, power_name) in [
            (THERMAL_ENERGY_CONSUMPTION_DHW, THERMAL_POWER_CONSUMPTION_DHW),
            (THERMAL_ENERGY_FROM_HEAT_GENERATOR, THERMAL_POWER_FROM_HEAT_GENERATOR),
            (THERMAL_ENERGY_FROM_SECONDARY_HEAT_GENERATOR, THERMAL_POWER_FROM_SECONDARY_HEAT_GENERATOR),
        ] {
            let energy = output_of(&handover, &outputs, energy_name);
            let power = output_of(&handover, &outputs, power_name);
            assert!((energy - power * hours).abs() <= 1e-9 * (1.0 + energy.abs()), "{energy_name}");
        }
        let demand_in_kg_per_second = litres * WATER_DENSITY_KG_PER_LITER / 900.0;
        assert_eq!(output_of(&handover, &outputs, WATER_MASS_FLOW_RATE_OF_DHW), demand_in_kg_per_second);
        let hot_water = output_of(&handover, &outputs, HOT_WATER_MASS_FLOW_RATE_FROM_STORAGE_IN_KG_PER_SECOND);
        assert!(hot_water > 0.0 && hot_water <= demand_in_kg_per_second, "the valve blends tank water");
        let step_mean = output_of(&handover, &outputs, STEP_MEAN_WATER_TEMPERATURE_TO_HEAT_GENERATOR_IN_CELSIUS);
        let tap_heat_in_watt_hour =
            hot_water * WATER_SPECIFIC_HEAT_J_PER_KG_K * (step_mean - 10.0) * 900.0 / JOULES_PER_WATT_HOUR;
        let published = output_of(&handover, &outputs, THERMAL_ENERGY_CONSUMPTION_DHW);
        assert!((published - tap_heat_in_watt_hour).abs() <= 1e-9 * published.abs(), "{published} Wh");
    }

    /// Catches a state snapshot that loses Python's dotted paths or a step that keeps a value from an earlier
    /// pass: the next step starts at the published end temperature, and a restored pass gives the outputs of a
    /// fresh pass from the same saved state.
    #[test]
    fn the_step_is_a_pure_function_of_the_saved_state_and_this_pass_inputs() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let mut twin = DhwStorageTwin::from_handover(&handover).expect("builds");
        let state = twin.get_state();
        assert_eq!(state.len(), 2);
        assert_eq!(state[0].0, "state.temperature_at_start_of_step_in_celsius");
        assert_eq!(state[1].0, "previous_state.temperature_at_start_of_step_in_celsius");
        assert_eq!(state[0].1, StateValue::Float(INITIAL_TEMPERATURE_IN_CELSIUS));
        assert_eq!(state[1].1, StateValue::Float(INITIAL_TEMPERATURE_IN_CELSIUS));

        let step = Step { timestep: 0, force_convergence: false };
        let outputs_of = |twin: &mut DhwStorageTwin, consumption: f64| {
            let mut outputs = Outputs::new(handover.output_names.len());
            twin.simulate(step, &inputs_with(&handover, &[(WATER_CONSUMPTION, consumption)]), &mut outputs)
                .expect("a step");
            outputs
        };
        twin.save_state();
        twin.restore_state();
        let first = outputs_of(&mut twin, 30.0);
        let end = output_of(&handover, &first, WATER_TEMPERATURE_AT_END_OF_STEP_IN_CELSIUS);
        assert_eq!(twin.get_state()[0].1, StateValue::Float(end), "the state holds the published end temperature");
        twin.restore_state();
        let _other = outputs_of(&mut twin, 120.0);
        assert_eq!(twin.get_state()[1].1, StateValue::Float(INITIAL_TEMPERATURE_IN_CELSIUS));
        twin.restore_state();
        let again = outputs_of(&mut twin, 30.0);
        assert_eq!(first.values(), again.values());
    }

    /// Catches a debug state round trip that drops Python's dotted paths, the float kind its dataclass declares,
    /// or the refusal of a value of another kind, even though no hand-over declares the paths any more.
    #[test]
    fn the_debug_state_round_trips_through_python_paths() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let mut twin = DhwStorageTwin::from_handover(&handover).expect("builds");
        twin.set_state("state.temperature_at_start_of_step_in_celsius", &StateValue::Float(61.5))
            .expect("a float fits");
        twin.set_state("previous_state.temperature_at_start_of_step_in_celsius", &StateValue::Int(42))
            .expect("an int fits a float field");
        let entries = twin.get_state();
        assert_eq!(entries[0].1, StateValue::Float(61.5));
        assert_eq!(entries[1].1, StateValue::Float(42.0));
        twin.restore_state();
        assert_eq!(twin.get_state()[0].1, StateValue::Float(42.0));
        assert!(twin.set_state("state.no_such_field", &StateValue::Float(1.0)).is_ok(), "unknown paths are ignored");
        assert!(
            twin.set_state("state.temperature_at_start_of_step_in_celsius", &StateValue::Str("warm".to_string()))
                .is_err(),
            "a string fits no float field"
        );
    }

    /// Catches a negative coil flow or draw that is clamped instead of refused where Python refuses it: the
    /// class is the hydronics one and the message names the flow a caller must correct. Negative zero is not
    /// negative in Python's comparison, so it takes the ordinary step.
    #[test]
    fn the_twin_refuses_a_negative_coil_flow_and_a_negative_draw_where_python_does() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        for (name, value) in [(WATER_MASS_FLOW_RATE_FROM_HEAT_GENERATOR, -0.1), (WATER_CONSUMPTION, -5.0)] {
            let mut twin = DhwStorageTwin::from_handover(&handover).expect("builds");
            let inputs = inputs_with(&handover, &[(name, value)]);
            let mut outputs = Outputs::new(handover.output_names.len());
            let error = twin
                .simulate(Step { timestep: 0, force_convergence: false }, &inputs, &mut outputs)
                .expect_err("a negative flow");
            assert_eq!(error.class_name, "NegativeMassFlowError", "{name}");
            assert!(error.message.contains("must be >= 0 kg/s"), "{error}");
        }
        let mut twin = DhwStorageTwin::from_handover(&handover).expect("builds");
        let inputs = inputs_with(&handover, &[(WATER_CONSUMPTION, -0.0)]);
        let mut outputs = Outputs::new(handover.output_names.len());
        twin.simulate(Step { timestep: 0, force_convergence: false }, &inputs, &mut outputs)
            .expect("negative zero is not a negative demand");
    }

    /// Catches a zero or negative volume that is built as an empty tank instead of refused with Python's class
    /// and the field the caller must correct: the message names the water mass, 0.992 kg/l times the volume.
    #[test]
    fn a_tank_without_water_is_refused_with_value_error() {
        // The refused mass is the density times the volume, so a -1 l tank holds -0.992 kg of water.
        let negative_mass = format!("{}", -WATER_DENSITY_KG_PER_LITER);
        for (volume, mass) in [(0.0, "0.0"), (-1.0, negative_mass.as_str())] {
            let error = built_from(|json| json["config"][VOLUME_FIELD] = serde_json::json!(volume))
                .expect_err("a tank without water");
            assert_eq!(error.class_name, "ValueError", "{volume} l");
            assert_eq!(
                error.message,
                format!("The DHW water storage DHWStorage holds {mass} kg of water; a water storage needs a positive volume_heating_water_storage_in_liter.")
            );
        }
    }

    /// Catches a negative U that is silently clamped instead of refused by `check_constants`: the class is the
    /// hydronics one and the message names the derived UA, which is `-0.36` times the 250 l tank's surface of
    /// about 2.31 m², roughly -0.83 W/K. No recorded number is needed for that magnitude.
    #[test]
    fn a_negative_heat_transfer_coefficient_is_refused_with_the_hydronics_class() {
        let error = built_from(|json| json["config"][HEAT_TRANSFER_FIELD] = serde_json::json!(-0.36))
            .expect_err("a negative loss coefficient");
        assert_eq!(error.class_name, "NegativeHeatLossCoefficientError");
        assert!(error.message.starts_with("ua_w_per_k must be >= 0 W/K, got -"), "{error}");
        let reported: f64 = error
            .message
            .trim_start_matches("ua_w_per_k must be >= 0 W/K, got ")
            .trim_end_matches('.')
            .parse()
            .expect("the message reports a float");
        let expected = -0.36 * cylinder_surface_law(250.0);
        assert!((reported - expected).abs() <= 1e-6 * expected.abs(), "{reported} W/K, law gives {expected} W/K");
    }

    /// Catches a zero, negative or NaN step length that reaches the node step instead of being refused by its
    /// `check_constants` with Python's class and the readable part of its message.
    #[test]
    fn a_non_positive_step_length_is_refused_by_the_node_steps_check_constants() {
        let config = SimpleDHWStorageConfig {
            heat_transfer_coefficient_in_watt_per_m2_per_kelvin: 0.36,
            volume_heating_water_storage_in_liter: 250.0,
            installation_location: InstallationLocation::UnheatedSpace,
        };
        for seconds_per_timestep in [0.0, -1.0, f64::NAN] {
            let error = build(&config, seconds_per_timestep, "DHWStorage").expect_err("a bad step length");
            assert_eq!(error.class_name, "NonPositiveTimestepError", "{seconds_per_timestep} s");
            assert!(error.message.starts_with("dt_s must be > 0 s, got "), "{error}");
        }
        assert!(build(&config, 900.0, "DHWStorage").is_ok(), "a positive step length is accepted");
    }

    /// Catches a secondary coil whose two inputs are not both wired or both unwired: Python refuses the half
    /// wired coil at preparation, naming the storage and both inputs, and builds the other two wirings.
    #[test]
    fn a_coil_wired_by_half_is_refused_at_preparation() {
        for (temperature_is_wired, mass_flow_is_wired) in [(true, false), (false, true)] {
            let error = built_from(|json| {
                json["connected_inputs"][6] = serde_json::json!(temperature_is_wired);
                json["connected_inputs"][7] = serde_json::json!(mass_flow_is_wired);
            })
            .expect_err("a coil wired by half");
            assert_eq!(error.class_name, "CoilWiredByHalfError");
            assert!(error.message.contains("The storage 'DHWStorage'"), "{error}");
            assert!(error.message.contains(WATER_TEMPERATURE_FROM_SECONDARY_HEAT_GENERATOR), "{error}");
            assert!(error.message.contains(WATER_MASS_FLOW_RATE_FROM_SECONDARY_HEAT_GENERATOR), "{error}");
        }
        for both in [false, true] {
            let built = built_from(|json| {
                json["connected_inputs"][6] = serde_json::json!(both);
                json["connected_inputs"][7] = serde_json::json!(both);
            });
            assert!(built.is_ok(), "both inputs wired the same way: {both}");
        }
    }

    /// Catches a whole hand-over without simulation parameters that silently falls back to its own step length:
    /// reading the run's parameters must fail with Python's class and name the missing field.
    #[test]
    fn a_hand_over_without_simulation_parameters_is_refused() {
        let mut json = example_json();
        json.as_object_mut().expect("an object").remove("simulation_parameters");
        let handover = handover_of(&json);
        let error = handover.parameters().expect_err("no parameters");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("simulation_parameters"), "{error}");
        let error = DhwStorageTwin::from_handover(&handover).expect_err("no parameters");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("simulation_parameters"), "{error}");
    }
}
