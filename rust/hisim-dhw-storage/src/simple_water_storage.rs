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
//! [`hisim_twin::numbers`] and the mixed node's arithmetic from [`hisim_hydronics::engine`]. The step ignores
//! `force_convergence` and writes only to its state and outputs, so every pass of a timestep starts from the same
//! saved temperature.

use hisim_hydronics::engine as hydronics;
use hisim_hydronics::engine::NodeStep;
use hisim_twin::numbers::{py_float_repr, py_max, py_min};
use hisim_twin::{Fields, Handover, InputPort, Memento, Outputs, Refusal, StateRecord, StateValue, Step, Twin};

use crate::loadtypes::InstallationLocation;
use crate::ports::{DhwStorageInputs, DhwStorageOutputs};
use crate::{configuration, simulationparameters, sizing};

/// `SimpleDHWStorage.TAP_SOLVE_TOLERANCE_IN_KELVIN`: the tap solve's largest accepted residual, in K.
pub const TAP_SOLVE_TOLERANCE_IN_KELVIN: f64 = 1e-10;

/// `SimpleDHWStorage.TAP_SOLVE_MAXIMUM_ITERATIONS`: the most evaluations inside the bracket before the solve fails.
pub const TAP_SOLVE_MAXIMUM_ITERATIONS: usize = 200;

/// `SimpleDHWStorage.INITIAL_TEMPERATURE_IN_CELSIUS`: the tank's temperature before its first step, in °C.
pub const INITIAL_TEMPERATURE_IN_CELSIUS: f64 = 50.0;

/// `SimpleDHWStorageConfig.heat_transfer_coefficient_in_watt_per_m2_per_kelvin`'s dataclass default, in W/(m² K).
pub const DEFAULT_HEAT_TRANSFER_COEFFICIENT_IN_WATT_PER_M2_PER_KELVIN: f64 = 0.36;

/// `SimpleWaterStorage.IndoorAirTemperatureInCelsius`: the building's air temperature at the start of the step.
pub const INDOOR_AIR_TEMPERATURE_IN_CELSIUS: &str = "IndoorAirTemperatureInCelsius";

/// `SimpleWaterStorage.UnheatedCellarTemperatureInCelsius`: the temperature of the building's unheated cellar.
pub const UNHEATED_CELLAR_TEMPERATURE_IN_CELSIUS: &str = "UnheatedCellarTemperatureInCelsius";

/// `SimpleWaterStorage.OutsideAirTemperatureInCelsius`: the weather's outside temperature.
pub const OUTSIDE_AIR_TEMPERATURE_IN_CELSIUS: &str = "OutsideAirTemperatureInCelsius";

/// `SimpleWaterStorage.calculate_surface_area_of_storage`: cubic metres in one litre.
const CUBIC_METERS_PER_LITER: f64 = 1e-3;

/// `SimpleWaterStorage.calculate_surface_area_of_storage`: the cylinder's height in radii, `h = 4 r`.
const HEIGHT_IN_RADII: f64 = 4.0;

/// `SimpleWaterStorage.calculate_surface_area_of_storage`: the cube root's exponent, Python's `1 / 3`.
const CUBE_ROOT_EXPONENT: f64 = 1.0 / 3.0;

/// `np.pi`, the ratio of a circle's circumference to its diameter.
const PI: f64 = std::f64::consts::PI;

/// `SimpleDHWStorageConfig.volume_heating_water_storage_in_liter`: the field `build()` reads.
const VOLUME_FIELD: &str = "volume_heating_water_storage_in_liter";

/// `SimpleDHWStorageConfig.installation_location`: the field `__init__` reads.
const LOCATION_FIELD: &str = "installation_location";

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

/// Which end of the bracket the Illinois method moved last, or none yet (`IllinoisSide`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum IllinoisSide {
    /// No end has moved yet.
    None,
    /// The low end moved last.
    Low,
    /// The high end moved last.
    High,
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

hisim_twin::state_record! {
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

/// `SimpleDHWStorageConfig.from_dict`: the same three fields on the wire, with the two sizable ones still possibly
/// `AUTO` (`Sizable[float]` and `Sizable[InstallationLocation]`).
#[derive(Debug, Clone, Copy, PartialEq)]
struct DecodedConfig {
    /// The non-sized float field, in W/(m² K).
    heat_transfer_coefficient_in_watt_per_m2_per_kelvin: f64,
    /// The volume in l, or `None` while it still needs sizing.
    volume_heating_water_storage_in_liter: Option<f64>,
    /// The installation location, or `None` while it still needs sizing.
    installation_location: Option<InstallationLocation>,
}

impl DecodedConfig {
    /// `SimpleDHWStorageConfig.from_dict`: decode the three fields in the dataclass's order.
    ///
    /// A missing heat-transfer coefficient takes the dataclass default; a missing sizable field takes the `AUTO`
    /// sentinel. The location's decoder is the one that refuses an unknown enum spelling, before the sizing check.
    ///
    /// # Errors
    /// A `ValueError` or `TypeError` refusal where Python's decoders refuse a wire value.
    fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        Ok(Self {
            heat_transfer_coefficient_in_watt_per_m2_per_kelvin: sizing::decode_float_field(
                fields.value(HEAT_TRANSFER_FIELD).ok(),
                DEFAULT_HEAT_TRANSFER_COEFFICIENT_IN_WATT_PER_M2_PER_KELVIN,
                HEAT_TRANSFER_FIELD,
            )?,
            volume_heating_water_storage_in_liter: sizing::decode_sized_volume(fields.value(VOLUME_FIELD).ok())?,
            installation_location: sizing::decode_sized_location(fields.value(LOCATION_FIELD).ok())?,
        })
    }

    /// `Component.__init__`'s central sizing check and `concrete`, which `build()` and `__init__` call.
    ///
    /// # Errors
    /// A `ConfigSizingError` refusal naming every sizable field that is still unresolved.
    fn resolve(self, component_name: &str) -> Result<SimpleDHWStorageConfig, Refusal> {
        let mut unresolved = Vec::with_capacity(2);
        if self.volume_heating_water_storage_in_liter.is_none() {
            unresolved.push(sizing::UnresolvedField { name: VOLUME_FIELD, law: sizing::VOLUME_LAW });
        }
        if self.installation_location.is_none() {
            unresolved.push(sizing::UnresolvedField { name: LOCATION_FIELD, law: sizing::LOCATION_LAW });
        }
        sizing::check_resolved(component_name, &unresolved)?;
        Ok(SimpleDHWStorageConfig {
            heat_transfer_coefficient_in_watt_per_m2_per_kelvin: self
                .heat_transfer_coefficient_in_watt_per_m2_per_kelvin,
            volume_heating_water_storage_in_liter: sizing::concrete(
                self.volume_heating_water_storage_in_liter,
                VOLUME_FIELD,
            )?,
            installation_location: sizing::concrete(self.installation_location, LOCATION_FIELD)?,
        })
    }
}

/// `SimpleDHWStorage.build`: derive the tank's constants from the configuration and the run's step length.
///
/// The water mass is the volume times water's density; the surface is that of a cylinder four radii high; the tap
/// temperature is the warm-water demand minus its approach difference; the loss coefficient is the configured heat
/// transfer coefficient times that surface. Python checks the constants once, in `DhwTankProperties.__post_init__`.
///
/// # Errors
/// A `ValueError` refusal for a tank that holds no water, or the hydronics refusal of a loss coefficient, step
/// length or heat capacity the node step cannot integrate with.
fn build(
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

impl Twin for DhwStorageTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let decoded = DecodedConfig::from_fields(&handover.config)?;
        let parameters = handover.parameters()?;
        let seconds_per_timestep =
            simulationparameters::validated_seconds_per_timestep(parameters.seconds_per_timestep)?;
        let config = decoded.resolve(&handover.component_name)?;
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
            state: Memento { current: initial.clone(), saved: initial },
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
    use hisim_twin::Outputs;
    use std::cell::RefCell;

    /// A recorded whole hand-over of this component: a 250 l tank in an unheated cellar at 900 s.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// The valve request of the Python docstring: 0.05 kg/s at 40 °C, mains water at 10 °C.
    fn valve_request(t_tank_c: f64) -> MixingValveRequest {
        MixingValveRequest { t_tank_c, t_warm_c: 40.0, t_cold_c: 10.0, demand_kg_per_s: 0.05 }
    }

    /// One recorded configuration and the tank constants Python derives from it.
    type DerivedCase = (f64, f64, i64, &'static str, f64, f64, f64, f64, &'static str);

    /// A labelled change to the example hand-over.
    type ConfigChange = (&'static str, fn(&mut serde_json::Value));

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

    /// The three branches of the valve: blended above the tap temperature, unmixed below it, nothing at or below the
    /// mains temperature. A branch boundary off by one comparison changes the heat a cold tank books.
    #[test]
    fn mixing_valve_draw_follows_its_three_branches() {
        // Recorded from Python's SimpleDHWStorage.mixing_valve_draw.
        let cases: &[(f64, f64, f64)] = &[
            (55.0, 0.03333333333333333, 0.0),
            (40.0, 0.05, 0.0),
            (25.0, 0.05, 0.5),
            (10.0, 0.0, 1.0),
            (5.0, 0.0, 1.0),
        ];
        for (t_tank_c, hot_water_kg_per_s, unmet_fraction) in cases {
            let draw = mixing_valve_draw(&valve_request(*t_tank_c)).expect("a draw");
            assert_eq!(draw.hot_water_kg_per_s.to_bits(), hot_water_kg_per_s.to_bits(), "at {t_tank_c} °C");
            assert_eq!(draw.unmet_fraction.to_bits(), unmet_fraction.to_bits(), "at {t_tank_c} °C");
        }
    }

    /// The valve's two refusals must name Python's exception classes, not a plain ValueError.
    #[test]
    fn mixing_valve_draw_refuses_a_reversed_temperature_order_and_a_negative_demand() {
        let mut request = valve_request(50.0);
        request.t_warm_c = 10.0;
        let error = mixing_valve_draw(&request).expect_err("warm equals cold");
        assert_eq!(error.class_name, "ValveTemperatureOrderError");
        assert_eq!(
            error.message,
            "A mixing valve's warm temperature must be above its cold one, got t_warm_c=10.0, t_cold_c=10.0."
        );
        let mut request = valve_request(50.0);
        request.demand_kg_per_s = -0.1;
        let error = mixing_valve_draw(&request).expect_err("a negative demand");
        assert_eq!(error.class_name, "NegativeDemandError");
        assert_eq!(error.message, "demand_kg_per_s must be >= 0, got -0.1.");
    }

    /// A solve that evaluates only one end, or checks the high end first, would return the wrong side of a bracket
    /// whose both ends already satisfy the tolerance.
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

    /// When the low end does not satisfy the tolerance but the high one does, the high evaluation is returned,
    /// still after both ends were evaluated.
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

    /// A solve out of evaluations must refuse with Python's class and the bracket it was left with, not return a guess.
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

    /// The cubic residual `g(x) - x = -1e-6 (x - 80)^3` keeps the high end moving, so the Illinois halving of the
    /// low residual is what makes it converge: without it, the same solve uses all 200 evaluations and fails.
    /// The assumed temperatures below were recorded from Python's `solve_bracketed_fixed_point`.
    #[test]
    fn illinois_halving_follows_the_python_evaluation_sequence() {
        let evaluations = RefCell::new(Vec::new());
        let image_c = |value: &f64| {
            let distance = *value - 80.0;
            *value - 1e-6 * (distance * distance * distance)
        };
        let result = solve_bracketed_fixed_point(
            |assumed_c| {
                evaluations.borrow_mut().push(assumed_c);
                Ok(assumed_c)
            },
            image_c,
            &FixedPointRequest { low_c: 0.0, high_c: 100.0, tolerance_k: 1e-10, maximum_evaluations: 200 },
        )
        .expect("the Illinois solve converges");
        let expected: &[f64] = &[
            0.0,
            100.0,
            98.4615384615393,
            97.26618705036128,
            95.34899560851235,
            92.72932308304598,
            89.83413136854134,
            87.24126582481232,
            85.21890138502908,
            83.73113661166677,
            82.65777228635007,
            81.88908564847475,
            81.34072913417378,
            80.95054204221432,
            80.67339877099059,
            80.47680142229103,
            80.3374694649768,
            80.23878749118234,
            80.16892875567481,
            80.11949099824457,
            80.0845131914699,
            80.05976985082268,
            80.042269206872,
        ];
        let got = evaluations.borrow();
        assert_eq!(got.len(), expected.len(), "the halving changes the number of evaluations: {got:?}");
        for (got, expected) in got.iter().zip(expected.iter()) {
            assert_eq!(got.to_bits(), expected.to_bits(), "a halved residual moves the bracket differently");
        }
        assert_eq!(result.to_bits(), 80.042269206872_f64.to_bits());
    }

    /// A coil that moves no water brings no temperature into the bracket; including its supply would widen the solve's
    /// bracket away from every temperature the node actually mixes.
    #[test]
    fn a_temperature_range_leaves_out_inflows_without_flow() {
        let range = TemperatureRange::of_node(50.0, &[(0.2, 70.0), (0.0, 200.0), (0.03, 5.0)], &[10.0, 20.0]);
        assert_eq!(range.low_c, 5.0);
        assert_eq!(range.high_c, 70.0);
    }

    /// Without a demand (or with a negative one) the tap valve is not solved at all: one node step with no hot water
    /// and no unmet share. A negative demand is refused later, when its heat is published.
    #[test]
    fn solve_tank_step_without_a_positive_demand_takes_one_node_step() {
        let tank = DhwTankProperties {
            heat_capacity_in_joule_per_kelvin: 1036640.0,
            loss_coefficient_in_watt_per_kelvin: 0.8303715668898128,
            tap_temperature_in_celsius: 40.0,
            mains_water_temperature_in_celsius: 10.0,
            seconds_per_timestep: 900.0,
        };
        for demand_in_kg_per_second in [0.0, -0.01] {
            let step = solve_tank_step(
                &TankStepConditions {
                    start_temperature_in_celsius: 50.0,
                    generator_inflows: [(0.2, 70.0), (0.0, 0.0)],
                    demand_in_kg_per_second,
                    surrounding_temperature_in_celsius: 20.0,
                },
                &tank,
            )
            .expect("a node step");
            assert_eq!(step.hot_water_mass_flow_in_kg_per_second, 0.0);
            assert_eq!(step.unmet_fraction, 0.0);
            assert_eq!(step.node.heat_in_j_per_inflow.len(), 3);
        }
    }

    /// A configuration's location must pick the surrounding input and the output the standby loss goes to; the other
    /// output stays 0. No hand-written input name reaches the component any more.
    #[test]
    fn the_surrounding_temperature_and_the_loss_follow_the_installation_location() {
        let cases: &[(&str, &str, f64, bool)] = &[
            ("heated_zone", "IndoorAirTemperatureInCelsius", 22.0, true),
            ("unheated_space", "UnheatedCellarTemperatureInCelsius", 9.0, false),
            ("outdoors", "OutsideAirTemperatureInCelsius", -3.5, false),
        ];
        for (location, input_name, picked_temperature, into_heated_zone) in cases {
            let mut json = example_json();
            json["config"][LOCATION_FIELD] = serde_json::json!(location);
            let handover = handover_of(&json);
            let mut twin = DhwStorageTwin::from_handover(&handover).expect("builds");
            assert_eq!(twin.surrounding_temperature_input.name, *input_name, "{location}");
            let mut inputs = vec![0.0; handover.input_names.len()];
            for (name, temperature) in [
                ("IndoorAirTemperatureInCelsius", 22.0),
                ("UnheatedCellarTemperatureInCelsius", 9.0),
                ("OutsideAirTemperatureInCelsius", -3.5),
            ] {
                let index = handover.input_names.iter().position(|candidate| candidate == name).expect("declared");
                inputs[index] = temperature;
            }
            let mut outputs = Outputs::new(handover.output_names.len());
            twin.simulate(Step { timestep: 0, force_convergence: false }, &inputs, &mut outputs).expect("a step");
            let value_of = |name: &str| {
                let index = handover.output_names.iter().position(|candidate| candidate == name).expect("declared");
                outputs.values()[index].expect("set in every step")
            };
            assert_eq!(value_of("SurroundingTemperatureInCelsius"), *picked_temperature, "{location}");
            let heat_to_heated_zone = value_of("HeatToHeatedZoneInWatt");
            let heat_loss = value_of("HeatLossInWatt");
            if *into_heated_zone {
                assert!(heat_to_heated_zone > 0.0, "{location}");
                assert_eq!(heat_loss, 0.0, "{location}");
            } else {
                assert_eq!(heat_to_heated_zone, 0.0, "{location}");
                assert!(heat_loss > 0.0, "{location}");
            }
        }
    }

    /// The state snapshot must use Python's dotted paths, and a restored pass must give the outputs of a fresh pass:
    /// a step that kept a value from an earlier pass would drift through the fixed-point iteration.
    #[test]
    fn the_step_is_a_pure_function_of_the_saved_state_and_this_pass_inputs() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let mut twin = DhwStorageTwin::from_handover(&handover).expect("builds");
        let state = twin.get_state();
        assert_eq!(state.len(), 2);
        assert_eq!(state[0].0, "state.temperature_at_start_of_step_in_celsius");
        assert_eq!(state[1].0, "previous_state.temperature_at_start_of_step_in_celsius");
        assert_eq!(state[0].1, StateValue::Float(50.0));
        assert_eq!(state[1].1, StateValue::Float(50.0));

        let inputs_for = |consumption: f64| {
            let mut inputs = vec![0.0; handover.input_names.len()];
            let index = handover.input_names.iter().position(|name| name == "WaterConsumption").expect("declared");
            inputs[index] = consumption;
            inputs
        };
        let step = Step { timestep: 0, force_convergence: false };
        let outputs_of = |twin: &mut DhwStorageTwin, consumption: f64| {
            let mut outputs = Outputs::new(handover.output_names.len());
            twin.simulate(step, &inputs_for(consumption), &mut outputs).expect("a step");
            outputs
        };
        twin.save_state();
        twin.restore_state();
        let first = outputs_of(&mut twin, 30.0);
        twin.restore_state();
        let _other = outputs_of(&mut twin, 120.0);
        twin.restore_state();
        let again = outputs_of(&mut twin, 30.0);
        assert_eq!(first.values(), again.values());
    }

    /// `get_state` and `set_state` stay for debugging of a whole component: both state copies use Python's dotted
    /// paths and the float kind its dataclass declares, even though no hand-over declares them any more.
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

    /// A negative coil flow is refused by the node step, and a negative draw by the circuit power of its heat,
    /// with the same Python exception classes the harness compares.
    #[test]
    fn the_twin_refuses_a_negative_coil_flow_and_a_negative_draw_where_python_does() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        for (name, value, class_name) in [
            ("WaterMassFlowRateFromHeatGenerator", -0.1, "NegativeMassFlowError"),
            ("WaterConsumption", -5.0, "NegativeMassFlowError"),
        ] {
            let mut twin = DhwStorageTwin::from_handover(&handover).expect("builds");
            let mut inputs = vec![0.0; handover.input_names.len()];
            inputs[handover.input_names.iter().position(|candidate| candidate == name).expect("declared")] = value;
            let mut outputs = Outputs::new(handover.output_names.len());
            let error = twin
                .simulate(Step { timestep: 0, force_convergence: false }, &inputs, &mut outputs)
                .expect_err("a negative flow");
            assert_eq!(error.class_name, class_name, "{name}");
        }
    }

    /// The values Python's `SimpleDHWStorage.build` derives from four realized configurations, recorded with
    /// `hisim.rust_engine.standin.component_from_handover` on whole hand-overs of the example's shape. A wrong
    /// density, surface, tap temperature or step length shows here before any trace is replayed.
    #[test]
    fn the_constructor_derives_the_tank_constants_as_python_does() {
        // volume, coefficient, seconds, location, C in J/K, UA in W/K, tap in °C, mains in °C, picked input.
        let cases: &[DerivedCase] = &[
            (
                250.0,
                0.36,
                900,
                "unheated_space",
                1036640.0,
                0.8303715668898128,
                40.0,
                10.0,
                UNHEATED_CELLAR_TEMPERATURE_IN_CELSIUS,
            ),
            (
                500.0,
                0.9,
                60,
                "heated_zone",
                2073280.0,
                3.2953317470134276,
                40.0,
                10.0,
                INDOOR_AIR_TEMPERATURE_IN_CELSIUS,
            ),
            (150.0, 2.0, 900, "outdoors", 621984.0, 3.2817145183436645, 40.0, 10.0, OUTSIDE_AIR_TEMPERATURE_IN_CELSIUS),
            (
                123.456,
                0.36,
                60,
                "HEATED_ZONE",
                511917.71135999996,
                0.5187848263971314,
                40.0,
                10.0,
                INDOOR_AIR_TEMPERATURE_IN_CELSIUS,
            ),
        ];
        for (volume, coefficient, seconds, location, heat_capacity, loss, tap, mains, picked) in cases {
            let mut json = example_json();
            json["config"][VOLUME_FIELD] = serde_json::json!(volume);
            json["config"][HEAT_TRANSFER_FIELD] = serde_json::json!(coefficient);
            json["config"][LOCATION_FIELD] = serde_json::json!(location);
            json["simulation_parameters"]["seconds_per_timestep"] = serde_json::json!(seconds);
            let handover = handover_of(&json);
            let twin = DhwStorageTwin::from_handover(&handover).expect("builds");
            assert_eq!(
                twin.tank.heat_capacity_in_joule_per_kelvin.to_bits(),
                heat_capacity.to_bits(),
                "C of {volume} l"
            );
            assert_eq!(twin.tank.loss_coefficient_in_watt_per_kelvin.to_bits(), loss.to_bits(), "UA of {volume} l");
            assert_eq!(twin.tank.tap_temperature_in_celsius.to_bits(), tap.to_bits(), "tap of {volume} l");
            assert_eq!(twin.tank.mains_water_temperature_in_celsius.to_bits(), mains.to_bits(), "mains of {volume} l");
            assert_eq!(twin.tank.seconds_per_timestep.to_bits(), (*seconds as f64).to_bits(), "dt of {volume} l");
            assert_eq!(twin.seconds_per_timestep.to_bits(), (*seconds as f64).to_bits(), "self.seconds_per_timestep");
            assert_eq!(twin.surrounding_temperature_input.name, *picked, "surroundings of {location}");
            assert_eq!(twin.get_state()[0].1, StateValue::Float(INITIAL_TEMPERATURE_IN_CELSIUS));
        }
    }

    /// `SimpleWaterStorage.calculate_surface_area_of_storage` on four volumes, recorded from Python: the cylinder
    /// geometry and `np.pi` must agree in the last bit for the loss coefficient to agree.
    #[test]
    fn the_storage_surface_keeps_pythons_bits() {
        let cases: &[(f64, f64)] = &[
            (250.0, 2.306587685805036),
            (500.0, 3.6614797189038084),
            (150.0, 1.6408572591718322),
            (123.456, 1.441068962214254),
        ];
        for (volume, surface_in_m2) in cases {
            assert_eq!(calculate_surface_area_of_storage(*volume).to_bits(), surface_in_m2.to_bits(), "{volume} l");
        }
    }

    /// `SimpleDHWStorage.refuse_a_tank_without_water`: a zero or negative volume leaves the tank with no water.
    #[test]
    fn a_tank_without_water_is_refused_with_value_error() {
        for (volume, mass) in [(0.0, "0.0"), (-1.0, "-0.992")] {
            let error = built_from(|json| json["config"][VOLUME_FIELD] = serde_json::json!(volume))
                .expect_err("a tank without water");
            assert_eq!(error.class_name, "ValueError", "{volume} l");
            assert_eq!(
                error.message,
                format!("The DHW water storage DHWStorage holds {mass} kg of water; a water storage needs a positive volume_heating_water_storage_in_liter.")
            );
        }
    }

    /// `DhwTankProperties.__post_init__`: a negative loss coefficient reaches `MixedNode.check_constants`.
    #[test]
    fn a_negative_heat_transfer_coefficient_is_refused_with_the_hydronics_class() {
        let error = built_from(|json| json["config"][HEAT_TRANSFER_FIELD] = serde_json::json!(-0.36))
            .expect_err("a negative loss coefficient");
        assert_eq!(error.class_name, "NegativeHeatLossCoefficientError");
        assert_eq!(error.message, "ua_w_per_k must be >= 0 W/K, got -0.8303715668898128.");
    }

    /// A step length of zero is refused by `SimulationParameters.validated_window` before the tank is built; a
    /// direct `build` also reaches `MixedNode.check_constants`, which names its own class.
    #[test]
    fn a_non_positive_step_length_is_refused_before_the_first_step() {
        let error = built_from(|json| json["simulation_parameters"]["seconds_per_timestep"] = serde_json::json!(0))
            .expect_err("a zero step length");
        assert_eq!(error.class_name, "SimulationWindowError");
        assert_eq!(error.message, "seconds_per_timestep must be a positive number of seconds, not 0.");
        let config = SimpleDHWStorageConfig {
            heat_transfer_coefficient_in_watt_per_m2_per_kelvin: 0.36,
            volume_heating_water_storage_in_liter: 250.0,
            installation_location: InstallationLocation::UnheatedSpace,
        };
        let error = build(&config, 0.0, "DHWStorage").expect_err("a zero dt in the node step");
        assert_eq!(error.class_name, "NonPositiveTimestepError");
    }

    /// `Component.__init__` refuses every form of an unresolved sizable field: AUTO, null, a missing key and a
    /// blank volume, with the law of each field in one message.
    #[test]
    fn an_unrealized_configuration_is_refused_with_config_sizing_error() {
        let changes: &[ConfigChange] = &[
            ("volume AUTO", |json| json["config"][VOLUME_FIELD] = serde_json::json!(sizing::AUTO_SPELLING)),
            ("volume null", |json| json["config"][VOLUME_FIELD] = serde_json::Value::Null),
            ("volume missing", |json| {
                json["config"].as_object_mut().expect("an object").remove(VOLUME_FIELD);
            }),
            ("volume blank", |json| json["config"][VOLUME_FIELD] = serde_json::json!("  ")),
            ("location AUTO", |json| json["config"][LOCATION_FIELD] = serde_json::json!(sizing::AUTO_SPELLING)),
            ("location null", |json| json["config"][LOCATION_FIELD] = serde_json::Value::Null),
            ("location missing", |json| {
                json["config"].as_object_mut().expect("an object").remove(LOCATION_FIELD);
            }),
        ];
        for (label, change) in changes {
            let error = built_from(change).expect_err("an unresolved field");
            assert_eq!(error.class_name, "ConfigSizingError", "{label}");
            assert!(error.message.contains("still requires sizing in 1 field(s):"), "{label}: {error}");
        }
        let error = built_from(|json| {
            json["config"][VOLUME_FIELD] = serde_json::Value::Null;
            json["config"][LOCATION_FIELD] = serde_json::json!(sizing::AUTO_SPELLING);
        })
        .expect_err("two unresolved fields");
        assert!(error.message.contains("still requires sizing in 2 field(s):"), "{error}");
        assert!(error.message.contains(sizing::VOLUME_LAW), "{error}");
        assert!(error.message.contains(sizing::LOCATION_LAW), "{error}");
    }

    /// `_sizable_decoder` refuses a location that names no `InstallationLocation` member, with Python's message.
    #[test]
    fn an_unknown_installation_location_is_refused_with_value_error() {
        let error = built_from(|json| json["config"][LOCATION_FIELD] = serde_json::json!("cellar"))
            .expect_err("an unknown location");
        assert_eq!(error.class_name, "ValueError");
        assert_eq!(
            error.message,
            "SimpleDHWStorageConfig.installation_location is set to 'cellar', which names no member of \
             InstallationLocation; write one of HEATED_ZONE ('heated_zone'), UNHEATED_SPACE ('unheated_space'), \
             OUTDOORS ('outdoors'), or AUTO."
        );
    }

    /// `SimpleDHWStorage.i_prepare_simulation` refuses a secondary coil whose two inputs are not both wired or
    /// both unwired; the whole component reads the connected flags of its ports.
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
        }
        for both in [false, true] {
            let built = built_from(|json| {
                json["connected_inputs"][6] = serde_json::json!(both);
                json["connected_inputs"][7] = serde_json::json!(both);
            });
            assert!(built.is_ok(), "both inputs wired the same way: {both}");
        }
    }

    /// A missing heat-transfer coefficient takes the dataclass default, as Python's `from_dict` does; a null one
    /// reaches the multiplication as `None` and is refused with Python's TypeError.
    #[test]
    fn the_heat_transfer_coefficient_keeps_pythons_default_and_type_error() {
        let twin = built_from(|json| {
            json["config"].as_object_mut().expect("an object").remove(HEAT_TRANSFER_FIELD);
        })
        .expect("the default builds");
        assert_eq!(twin.tank.loss_coefficient_in_watt_per_kelvin.to_bits(), 0.8303715668898128_f64.to_bits());
        let error = built_from(|json| json["config"][HEAT_TRANSFER_FIELD] = serde_json::Value::Null)
            .expect_err("a null coefficient");
        assert_eq!(error.class_name, "TypeError");
        assert_eq!(error.message, "unsupported operand type(s) for *: 'NoneType' and 'float'");
    }

    /// A whole hand-over has no simulation parameters only when it was written for a twin of the step; reading the
    /// run's parameters must fail then, not silently use the hand-over's step length.
    #[test]
    fn a_hand_over_without_simulation_parameters_is_refused() {
        let mut json = example_json();
        json.as_object_mut().expect("an object").remove("simulation_parameters");
        let handover = handover_of(&json);
        assert_eq!(handover.parameters().expect_err("no parameters").class_name, "ValueError");
        assert_eq!(DhwStorageTwin::from_handover(&handover).expect_err("no parameters").class_name, "ValueError");
    }
}
