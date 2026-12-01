//! `hisim/components/solar_thermal_system.py`: the whole `SolarThermalSystem` component in plain Rust.
//!
//! [`SolarThermalSystemTwin`] mirrors `SolarThermalSystemConfig`'s realized fields, `flat_plate_collector_heat_w_m2`,
//! `FlatPlateCollectorCurve`, `SolarThermalSystemState`, `SolarThermalSystem.__init__`, `i_prepare_simulation`,
//! `i_simulate`, `i_save_state` and `i_restore_state`. Python's operations and their order are kept, including its
//! `max`, its float divisions and the energy's multiplication by the step length before its division by the joules of
//! a watt hour. Reports, costs and default connections stay Python's; the configuration's generic decoding and
//! validation belong to the reader that wrote the realized hand-over.
//!
//! The weather's irradiance reaches the component through its ports every step; the plane-of-array irradiance is a
//! cache of one step, keyed by the timestep and the weather, and is not part of the saved state.

use hisim_component::numbers::py_max;
use hisim_component::{Component, Fields, Handover, Memento, Outputs, Refusal, SimulationParameters, StateValue, Step};
use hisim_hydronics::engine::{
    fluid_stream_at_part_load, fluid_stream_carrying, fluid_stream_idle, FluidStream, JOULES_PER_WATT_HOUR,
    WATER_SPECIFIC_HEAT_J_PER_KG_K,
};

use crate::part_load::PartLoadCommand;
use crate::ports::{SolarThermalSystemInputs, SolarThermalSystemOutputs};
use crate::pumps::{py_div, FixedLiftPump, FixedLiftPumpRequest, OperatingPointRequest, PumpOperatingPoint};
use crate::pvlib_irradiance::{plane_of_array_irradiance_w_m2, PlaneOfArrayRequest};

/// `SolarThermalSystem.SECONDS_PER_HOUR`: seconds in an hour, the divisor of the pump's per-hour flows.
const SECONDS_PER_HOUR: f64 = 3600.0;

/// `SolarThermalSystem.PUMP_POWER_IN_WATT`: a current high-efficiency circulator's electricity, in W.
const PUMP_POWER_IN_WATT: f64 = 10.0;

/// `SolarThermalSystem.OLD_PUMP_POWER_IN_WATT`: an old, uncontrolled circulator's electricity, in W.
const OLD_PUMP_POWER_IN_WATT: f64 = 35.0;

/// `SolarThermalSystemConfig`, read from the realized configuration in the dataclass's field order.
///
/// The identity's `component_id` is the reader's business, not the step's, so it is not read here. The five optional
/// costs, the footprint, the lifetime and the source weight are read as their declared types but only the reports
/// and the wiring use them; keeping them makes this struct the whole configuration Python realized.
#[derive(Debug, Clone, PartialEq)]
pub struct SolarThermalSystemConfig {
    /// Compass direction the collector plane faces, in degrees clockwise from north.
    pub azimuth: f64,
    /// Inclination of the collector plane against the horizontal, in degrees.
    pub tilt: f64,
    /// Optical efficiency of the collector curve.
    pub eta_0: f64,
    /// First-order thermal loss coefficient, in W/(m² K).
    pub a_1_w_m2_k: f64,
    /// Second-order thermal loss coefficient, in W/(m² K²).
    pub a_2_w_m2_k: f64,
    /// Whether an old, uncontrolled solar pump is installed.
    pub old_solar_pump: bool,
    /// CO2 footprint of the investment, in kg, or `None`.
    pub device_co2_footprint_in_kg: Option<f64>,
    /// Investment costs, in Euro, or `None`.
    pub investment_costs_in_euro: Option<f64>,
    /// Lifetime, in years, or `None`.
    pub lifetime_in_years: Option<f64>,
    /// Maintenance costs, in Euro per year, or `None`.
    pub maintenance_costs_in_euro_per_year: Option<f64>,
    /// Subsidy as a percentage of the investment costs, or `None`.
    pub subsidy_as_percentage_of_investment_costs: Option<f64>,
    /// The component's place in the control hierarchy, a Python `int`.
    pub source_weight: i64,
    /// Collector area, in m², sized to the building before the hand-over was written.
    pub area_m2: f64,
    /// The lift from inlet to outlet the solar pump aims at, in K.
    pub pump_target_lift_in_kelvin: f64,
    /// The pump's smallest flow per m² of collector, in kg/(m² h).
    pub pump_minimum_mass_flow_in_kg_per_hour_per_m2: f64,
    /// The pump's largest flow per m² of collector, in kg/(m² h).
    pub pump_maximum_mass_flow_in_kg_per_hour_per_m2: f64,
}

impl SolarThermalSystemConfig {
    /// Read the realized fields as the types the configuration class declares.
    ///
    /// # Errors
    /// A `ValueError` refusal for a missing or mistyped field. A `null` is read as a NaN for a `float` field and as
    /// `None` for an `Optional[float]` one, as the strict JSON of a hand-over writes them.
    pub fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        Ok(Self {
            azimuth: fields.f64_or_nan("azimuth")?,
            tilt: fields.f64_or_nan("tilt")?,
            eta_0: fields.f64_or_nan("eta_0")?,
            a_1_w_m2_k: fields.f64_or_nan("a_1_w_m2_k")?,
            a_2_w_m2_k: fields.f64_or_nan("a_2_w_m2_k")?,
            old_solar_pump: fields.bool("old_solar_pump")?,
            device_co2_footprint_in_kg: fields.optional_f64("device_co2_footprint_in_kg")?,
            investment_costs_in_euro: fields.optional_f64("investment_costs_in_euro")?,
            lifetime_in_years: fields.optional_f64("lifetime_in_years")?,
            maintenance_costs_in_euro_per_year: fields.optional_f64("maintenance_costs_in_euro_per_year")?,
            subsidy_as_percentage_of_investment_costs: fields
                .optional_f64("subsidy_as_percentage_of_investment_costs")?,
            source_weight: fields.i64("source_weight")?,
            area_m2: fields.f64_or_nan("area_m2")?,
            pump_target_lift_in_kelvin: fields.f64_or_nan("pump_target_lift_in_kelvin")?,
            pump_minimum_mass_flow_in_kg_per_hour_per_m2: fields
                .f64_or_nan("pump_minimum_mass_flow_in_kg_per_hour_per_m2")?,
            pump_maximum_mass_flow_in_kg_per_hour_per_m2: fields
                .f64_or_nan("pump_maximum_mass_flow_in_kg_per_hour_per_m2")?,
        })
    }
}

/// `flat_plate_collector_heat_w_m2`'s keyword-only arguments.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct HeatRequest {
    /// The collector's inlet temperature, in °C.
    pub inlet_temperature_in_celsius: f64,
    /// How far the mean temperature lies above the inlet, in K.
    pub inlet_to_mean_temperature_difference_in_kelvin: f64,
    /// The outside air temperature, in °C.
    pub ambient_temperature_in_celsius: f64,
    /// The irradiance on the collector plane, in W/m².
    pub irradiance_in_watt_per_m2: f64,
}

/// `FlatPlateCollectorCurve.lift_at_mass_flow_in_kelvin`'s keyword-only arguments.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct LiftRequest {
    /// The collector's inlet temperature, in °C.
    pub inlet_temperature_in_celsius: f64,
    /// The outside air temperature, in °C.
    pub ambient_temperature_in_celsius: f64,
    /// The irradiance on the collector plane, in W/m².
    pub irradiance_in_watt_per_m2: f64,
    /// The flow through one m² of collector, in kg/(s m²).
    pub mass_flow_in_kg_per_second_per_m2: f64,
}

/// `FlatPlateCollectorCurve.stagnation_temperature_in_celsius`'s keyword-only arguments.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct StagnationRequest {
    /// The outside air temperature, in °C.
    pub ambient_temperature_in_celsius: f64,
    /// The irradiance on the collector plane, in W/m².
    pub irradiance_in_watt_per_m2: f64,
}

/// `FlatPlateCollectorCurve`: one flat-plate collector's efficiency curve, `eta_0 - a_1 dT / G - a_2 dT² / G`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct FlatPlateCollectorCurve {
    /// The optical efficiency, dimensionless.
    pub eta_0: f64,
    /// The linear heat loss coefficient, in W/(m² K).
    pub a_1_in_watt_per_m2_per_kelvin: f64,
    /// The quadratic heat loss coefficient, in W/(m² K²).
    pub a_2_in_watt_per_m2_per_kelvin_squared: f64,
}

/// `np.float64`'s `delta_t**2`: CPython's `float.__pow__`, a libm `pow`, not a squaring by multiplication.
///
/// A `np.float64` is a Python `float` here, and `pow(x, 2.0)` differs from `x * x` in the last bit for some values;
/// Python's efficiency curve uses that result. The hint keeps the compiler from folding `powf(2.0)` back into a
/// multiplication, which would lose the difference. An overflow of a finite base Python refuses with
/// `OverflowError`; it cannot arise from the temperatures and irradiances of a collector step.
fn numpy_float_square(value: f64) -> f64 {
    value.powf(std::hint::black_box(2.0))
}

/// Python's `math.sqrt`, which raises `ValueError` on a negative argument and passes a NaN through.
///
/// # Errors
/// A `ValueError` refusal with Python's message for a negative argument.
fn math_sqrt(value: f64) -> Result<f64, Refusal> {
    if value < 0.0 {
        return Err(Refusal::value_error("math domain error"));
    }
    Ok(value.sqrt())
}

impl FlatPlateCollectorCurve {
    /// `flat_plate_collector_heat_w_m2`: `eta_0 G - a_1 dT - a_2 dT²`, clipped at an efficiency of zero.
    ///
    /// The operations and their order are oemof's: `dT` first, its square as a `np.float64` power, then the two
    /// loss terms divided by the irradiance one by one, and only then the multiplication of the efficiency by the
    /// irradiance.
    pub fn heat_in_watt_per_m2(&self, request: &HeatRequest) -> f64 {
        let irradiance = request.irradiance_in_watt_per_m2;
        let delta_t = request.inlet_temperature_in_celsius + request.inlet_to_mean_temperature_difference_in_kelvin
            - request.ambient_temperature_in_celsius;
        let mut efficiency = 0.0;
        if irradiance > 0.0 {
            let eta = self.eta_0
                - self.a_1_in_watt_per_m2_per_kelvin * delta_t / irradiance
                - self.a_2_in_watt_per_m2_per_kelvin_squared * numpy_float_square(delta_t) / irradiance;
            if eta > 0.0 {
                efficiency = eta;
            }
        }
        efficiency * irradiance
    }

    /// `FlatPlateCollectorCurve.lift_at_mass_flow_in_kelvin`: the lift at which the water carries the curve's heat.
    ///
    /// The root of `a_2 / 4 L² + linear L - q_0 = 0`, in the form that stays exact for `a_2 = 0`; `q_0` is the
    /// curve's heat at a mean temperature equal to the inlet.
    ///
    /// # Errors
    /// A `ValueError` refusal where Python's `math.sqrt` meets a negative discriminant, and a
    /// `ZeroDivisionError` refusal where Python divides by a zero denominator.
    pub fn lift_at_mass_flow_in_kelvin(&self, request: &LiftRequest) -> Result<f64, Refusal> {
        let irradiance = request.irradiance_in_watt_per_m2;
        if irradiance <= 0.0 {
            return Ok(0.0);
        }
        let inlet_above_air_in_kelvin = request.inlet_temperature_in_celsius - request.ambient_temperature_in_celsius;
        let a_1 = self.a_1_in_watt_per_m2_per_kelvin;
        let a_2 = self.a_2_in_watt_per_m2_per_kelvin_squared;
        let heat_at_the_inlet_in_watt_per_m2 = self.eta_0 * irradiance
            - a_1 * inlet_above_air_in_kelvin
            - a_2 * inlet_above_air_in_kelvin * inlet_above_air_in_kelvin;
        if heat_at_the_inlet_in_watt_per_m2 <= 0.0 {
            return Ok(0.0);
        }
        let linear_in_watt_per_m2_per_kelvin = WATER_SPECIFIC_HEAT_J_PER_KG_K
            * request.mass_flow_in_kg_per_second_per_m2
            + a_1 / 2.0
            + a_2 * inlet_above_air_in_kelvin;
        let root = math_sqrt(
            linear_in_watt_per_m2_per_kelvin * linear_in_watt_per_m2_per_kelvin
                + a_2 * heat_at_the_inlet_in_watt_per_m2,
        )?;
        py_div(2.0 * heat_at_the_inlet_in_watt_per_m2, linear_in_watt_per_m2_per_kelvin + root)
    }

    /// `FlatPlateCollectorCurve.stagnation_temperature_in_celsius`: the air temperature plus the excess at which
    /// `eta_0 G = a_1 excess + a_2 excess²`.
    ///
    /// # Errors
    /// A `ValueError` refusal where Python's `math.sqrt` meets a negative discriminant, and a
    /// `ZeroDivisionError` refusal where Python divides by a zero loss coefficient.
    pub fn stagnation_temperature_in_celsius(&self, request: &StagnationRequest) -> Result<f64, Refusal> {
        let absorbed_in_watt_per_m2 = self.eta_0 * py_max(request.irradiance_in_watt_per_m2, 0.0);
        let a_1 = self.a_1_in_watt_per_m2_per_kelvin;
        let a_2 = self.a_2_in_watt_per_m2_per_kelvin_squared;
        let excess_in_kelvin = if a_2 > 0.0 {
            let discriminant = a_1 * a_1 + 4.0 * a_2 * absorbed_in_watt_per_m2;
            py_div(math_sqrt(discriminant)? - a_1, 2.0 * a_2)?
        } else {
            py_div(absorbed_in_watt_per_m2, a_1)?
        };
        Ok(request.ambient_temperature_in_celsius + excess_in_kelvin)
    }
}

hisim_component::state_record! {
    /// `SolarThermalSystemState`: whether the solar pump ran, in the step being iterated and in the saved one.
    pub struct SolarThermalSystemState {
        /// `pump_ran`: the controller signalled the pump on and it ran a part-load ratio above 0.
        pump_ran: bool,
    }
}

/// `SolarThermalSystem.plane_of_array_key`: the timestep and the weather the cached irradiance was computed from.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PlaneOfArrayKey {
    /// The timestep index, from 0.
    pub timestep: i64,
    /// The global horizontal irradiance, in W/m².
    pub global_horizontal_irradiance_w_m2: f64,
    /// The diffuse horizontal irradiance, in W/m².
    pub diffuse_horizontal_irradiance_w_m2: f64,
    /// The sun's apparent zenith, in degrees.
    pub apparent_zenith: f64,
    /// The sun's azimuth, in degrees.
    pub solar_azimuth: f64,
}

/// What `SolarThermalSystem.__init__` derives from the realized configuration and the run's parameters.
#[derive(Debug, Clone, PartialEq)]
pub struct SolarThermalSystemConstruction {
    /// `self.config`: the realized configuration, including the fields only the reports read.
    pub config: SolarThermalSystemConfig,
    /// `self.area_m2`: the collector area, read once at construction, in m².
    pub area_m2: f64,
    /// `self.collector_curve`: the flat-plate curve from the configuration's three coefficients.
    pub collector_curve: FlatPlateCollectorCurve,
    /// `self.pump`: the speed-controlled pump, with flows for the whole field in kg/s.
    pub pump: FixedLiftPump,
    /// `my_simulation_parameters.seconds_per_timestep`: the step length, in s.
    pub seconds_per_timestep: i64,
    /// `self.state` and `self.previous_state`: both start with a pump that did not run.
    pub state: Memento<SolarThermalSystemState>,
    /// `self.plane_of_array_key`: no calculation yet, reset again by `i_prepare_simulation`.
    pub plane_of_array_key: Option<PlaneOfArrayKey>,
    /// `self.plane_of_array_irradiance_w_m2`: `np.float64(0)` before the first step.
    pub plane_of_array_irradiance_w_m2: f64,
}

impl SolarThermalSystemConstruction {
    /// `SolarThermalSystem.__init__`: state, area, curve, pump and the empty irradiance cache, in Python's order.
    ///
    /// The pump's bounds are rated per m² of collector and per hour, so each is multiplied by the field's area and
    /// then divided by 3600 s, as Python's expression reads. `self.factor = 1.0` of `__init__` is unused by the
    /// step and so is not derived; the part-load command is built with the ports, in `from_handover`.
    ///
    /// # Errors
    /// A `ValueError` refusal for a target lift or flow bounds Python's `FixedLiftPump` refuses.
    pub fn from_config(config: &SolarThermalSystemConfig, parameters: &SimulationParameters) -> Result<Self, Refusal> {
        let state = Memento::from_initial_state(SolarThermalSystemState { pump_ran: false });
        let area_m2 = config.area_m2;
        let collector_curve = FlatPlateCollectorCurve {
            eta_0: config.eta_0,
            a_1_in_watt_per_m2_per_kelvin: config.a_1_w_m2_k,
            a_2_in_watt_per_m2_per_kelvin_squared: config.a_2_w_m2_k,
        };
        let pump = FixedLiftPump::new(&FixedLiftPumpRequest {
            target_lift_in_kelvin: config.pump_target_lift_in_kelvin,
            minimal_mass_flow_in_kg_per_second: config.pump_minimum_mass_flow_in_kg_per_hour_per_m2 * area_m2
                / SECONDS_PER_HOUR,
            maximal_mass_flow_in_kg_per_second: config.pump_maximum_mass_flow_in_kg_per_hour_per_m2 * area_m2
                / SECONDS_PER_HOUR,
        })?;
        Ok(Self {
            config: config.clone(),
            area_m2,
            collector_curve,
            pump,
            seconds_per_timestep: parameters.seconds_per_timestep,
            state,
            plane_of_array_key: None,
            plane_of_array_irradiance_w_m2: 0.0,
        })
    }
}

/// `SolarThermalSystem.collector_operating_point`'s keyword-only arguments.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CollectorOperatingPointRequest<'a> {
    /// `pump`: the collector's speed-controlled pump.
    pub pump: &'a FixedLiftPump,
    /// `curve`: the collector's efficiency curve.
    pub curve: &'a FlatPlateCollectorCurve,
    /// The collector's inlet temperature, in °C.
    pub inlet_temperature_in_celsius: f64,
    /// The outside air temperature, in °C.
    pub ambient_temperature_in_celsius: f64,
    /// The irradiance on the collector plane, in W/m².
    pub irradiance_in_watt_per_m2: f64,
    /// The collector area, in m².
    pub area_m2: f64,
}

/// `SolarThermalSystem.collector_operating_point`: the pump's flow and the lift the collector's curve gives at it.
///
/// The heat is evaluated at a mean temperature half the target lift above the inlet. Where that heat asks for a flow
/// outside the pump's bounds, the flow is the nearer bound and the lift is solved again on the curve at that flow;
/// a lift at or below 0 K leaves the pump standing.
///
/// # Errors
/// A refusal from the pump's float divisions, the curve's square root, or the division by the collector area.
pub fn collector_operating_point(request: &CollectorOperatingPointRequest<'_>) -> Result<PumpOperatingPoint, Refusal> {
    let heat_in_watt = request.curve.heat_in_watt_per_m2(&HeatRequest {
        inlet_temperature_in_celsius: request.inlet_temperature_in_celsius,
        inlet_to_mean_temperature_difference_in_kelvin: request.pump.target_lift_in_kelvin / 2.0,
        ambient_temperature_in_celsius: request.ambient_temperature_in_celsius,
        irradiance_in_watt_per_m2: request.irradiance_in_watt_per_m2,
    }) * request.area_m2;
    let point = request.pump.operating_point(&OperatingPointRequest {
        heat_power_in_watt: py_max(heat_in_watt, 0.0),
        return_temperature_in_celsius: request.inlet_temperature_in_celsius,
    })?;
    if !point.flow_is_clamped {
        return Ok(point);
    }
    let lift_in_kelvin = request.curve.lift_at_mass_flow_in_kelvin(&LiftRequest {
        inlet_temperature_in_celsius: request.inlet_temperature_in_celsius,
        ambient_temperature_in_celsius: request.ambient_temperature_in_celsius,
        irradiance_in_watt_per_m2: request.irradiance_in_watt_per_m2,
        mass_flow_in_kg_per_second_per_m2: py_div(point.mass_flow_in_kg_per_second, request.area_m2)?,
    })?;
    if lift_in_kelvin <= 0.0 {
        return Ok(PumpOperatingPoint {
            mass_flow_in_kg_per_second: 0.0,
            supply_temperature_in_celsius: request.inlet_temperature_in_celsius,
            flow_is_clamped: false,
        });
    }
    Ok(PumpOperatingPoint {
        mass_flow_in_kg_per_second: point.mass_flow_in_kg_per_second,
        supply_temperature_in_celsius: request.inlet_temperature_in_celsius + lift_in_kelvin,
        flow_is_clamped: true,
    })
}

/// `SolarThermalSystem.collector_circuit`: the stream of the collector's loop, idle without flow or a running pump.
///
/// # Errors
/// A `NegativeMassFlowError` refusal if the operating point's flow is negative, as `FluidStream.carrying` raises.
pub fn collector_circuit(
    operating_point: &PumpOperatingPoint,
    inlet_temperature_in_celsius: f64,
    pump_runs: bool,
) -> Result<FluidStream, Refusal> {
    if !pump_runs || operating_point.mass_flow_in_kg_per_second <= 0.0 {
        return Ok(fluid_stream_idle(inlet_temperature_in_celsius));
    }
    fluid_stream_carrying(
        operating_point.mass_flow_in_kg_per_second,
        operating_point.supply_temperature_in_celsius,
        inlet_temperature_in_celsius,
    )
}

/// `SolarThermalSystem.pump_power_in_watt`: 0 W standing, 35 W for an old pump, 10 W for a current one.
pub fn pump_power_in_watt(pump_runs: bool, is_old_pump: bool) -> f64 {
    if !pump_runs {
        return 0.0;
    }
    if is_old_pump {
        return OLD_PUMP_POWER_IN_WATT;
    }
    PUMP_POWER_IN_WATT
}

/// The nine outputs `i_simulate` sets after the part-load command has published the actual ratio.
#[derive(Debug, Clone, Copy, PartialEq)]
struct StepValues {
    /// The heat the collector's water carries, in W.
    thermal_power_output_w: f64,
    /// That heat over the step, in Wh.
    thermal_energy_output_wh: f64,
    /// The circuit's supply temperature, in °C.
    water_temperature_output_deg_c: f64,
    /// The circuit's mass flow, in kg/s.
    mass_flow_output_kg_s: f64,
    /// The collector's sensor at the start of the step, in °C.
    sensor_temperature_at_start_of_step_in_celsius: f64,
    /// The solar pump's electricity, in W.
    electric_power_demand_solar_pump_w: f64,
    /// The irradiance on the plane times the collector area, in W.
    solar_power_on_collector_w: f64,
    /// The solar power the collector does not deliver, in W.
    collector_heat_loss_w: f64,
    /// The pump's electricity, which leaves to outdoors, in W.
    solar_pump_heat_loss_w: f64,
}

/// The inputs of one pass, read in the order of `SolarThermalSystem.i_simulate`.
#[derive(Debug, Clone, Copy, PartialEq)]
struct StepConditions {
    /// The timestep index, part of the plane-of-array cache's key.
    timestep: i64,
    /// The controller's on/off signal for the solar pump.
    control_signal: f64,
    /// The global horizontal irradiance, in W/m².
    global_horizontal_irradiance_w_m2: f64,
    /// The diffuse horizontal irradiance, in W/m².
    diffuse_horizontal_irradiance_w_m2: f64,
    /// The outside air temperature, in °C.
    ambient_air_temperature_deg_c: f64,
    /// The sun's apparent zenith, in degrees.
    apparent_zenith_in_degrees: f64,
    /// The sun's azimuth, in degrees.
    solar_azimuth_in_degrees: f64,
    /// The storage's step mean, the collector's inlet, in °C.
    temperature_collector_inlet_deg_c: f64,
    /// The storage's start-of-step temperature, in °C.
    inlet_temperature_at_start_of_step_in_celsius: f64,
}

/// `SolarThermalSystem`: its configuration-derived values, step, ports, state and part-load command.
#[derive(Debug, Clone)]
pub struct SolarThermalSystemTwin {
    /// What `__init__` derived from the configuration and the run's parameters.
    construction: SolarThermalSystemConstruction,
    /// `self.component_name`, the object name of the part-load refusals.
    component_name: String,
    /// The component's inputs, bound to their positions.
    inputs: SolarThermalSystemInputs,
    /// The component's outputs, bound to their positions.
    outputs: SolarThermalSystemOutputs,
    /// `self.part_load_command`: the requested-ratio input and the actual-ratio output.
    part_load_command: PartLoadCommand,
}

/// The post-processing methods, `Component`'s refusing defaults until the twin ports its class's own (bead
/// 4fhq.37.3).
impl hisim_postprocessing::ComponentKpis for SolarThermalSystemTwin {}

impl Component for SolarThermalSystemTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let parameters = handover.parameters()?;
        let config = SolarThermalSystemConfig::from_fields(&handover.config)?;
        let construction = SolarThermalSystemConstruction::from_config(&config, parameters)?;
        let inputs = SolarThermalSystemInputs::bind(handover)?;
        let outputs = SolarThermalSystemOutputs::bind(handover)?;
        let part_load_command = PartLoadCommand {
            requested_ratio: inputs.requested_part_load_ratio,
            actual_ratio: outputs.actual_part_load_ratio,
        };
        let mut twin =
            Self { construction, component_name: handover.component_name.clone(), inputs, outputs, part_load_command };
        twin.i_prepare_simulation();
        Ok(twin)
    }

    fn simulate(&mut self, step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        let conditions = self.read_conditions(step, inputs);
        self.update_plane_of_array_irradiance(&conditions);
        let operating_point = self
            .operating_point(conditions.temperature_collector_inlet_deg_c, conditions.ambient_air_temperature_deg_c)?;
        let sensor_temperature = self.sensor_temperature_at_start_of_step_in_celsius(
            conditions.inlet_temperature_at_start_of_step_in_celsius,
            conditions.ambient_air_temperature_deg_c,
        )?;
        let pump_runs = conditions.control_signal != 0.0;
        let circuit = collector_circuit(&operating_point, conditions.temperature_collector_inlet_deg_c, pump_runs)?;
        let pump_actual_ratio =
            if pump_runs { self.part_load_command.requested_ratio(inputs, &self.component_name)? } else { 0.0 };
        let circuit = if pump_runs {
            fluid_stream_at_part_load(circuit, pump_actual_ratio, conditions.temperature_collector_inlet_deg_c)?
        } else {
            circuit
        };
        self.part_load_command.publish_actual_ratio(outputs, pump_actual_ratio, &self.component_name)?;
        self.construction.state.current = SolarThermalSystemState { pump_ran: pump_actual_ratio > 0.0 };
        let values = self.step_values(circuit, sensor_temperature, pump_actual_ratio, pump_runs);
        self.publish(outputs, &values);
        Ok(())
    }

    fn save_state(&mut self) {
        self.construction.state.save();
    }

    fn restore_state(&mut self) {
        self.construction.state.restore();
    }

    fn get_state(&self) -> Vec<(String, StateValue)> {
        let mut entries = Vec::new();
        self.construction.state.push_entries(&mut entries);
        entries
    }

    fn set_state(&mut self, path: &str, value: &StateValue) -> Result<(), Refusal> {
        self.construction.state.set(path, value)?;
        Ok(())
    }
}

impl SolarThermalSystemTwin {
    /// `SolarThermalSystem.i_prepare_simulation`: forget the plane-of-array key of an earlier run.
    ///
    /// The weather and the sun reach the component through its ports every step; nothing is precomputed and no
    /// prepared data is read.
    fn i_prepare_simulation(&mut self) {
        self.construction.plane_of_array_key = None;
    }

    /// The inputs of one pass, read in Python's order; `WaterMassFlowInput` is declared but not read.
    fn read_conditions(&self, step: Step, inputs: &[f64]) -> StepConditions {
        StepConditions {
            timestep: step.timestep,
            control_signal: self.inputs.control_signal.value(inputs),
            global_horizontal_irradiance_w_m2: self.inputs.ghi.value(inputs),
            diffuse_horizontal_irradiance_w_m2: self.inputs.dhi.value(inputs),
            ambient_air_temperature_deg_c: self.inputs.t_out.value(inputs),
            apparent_zenith_in_degrees: self.inputs.apparent_zenith.value(inputs),
            solar_azimuth_in_degrees: self.inputs.azimuth.value(inputs),
            temperature_collector_inlet_deg_c: self.inputs.water_temperature_input.value(inputs),
            inlet_temperature_at_start_of_step_in_celsius: self.inputs.inlet_temperature_at_start_of_step.value(inputs),
        }
    }

    /// `i_simulate`'s plane-of-array cache: compute the irradiance once for a timestep and its weather, and keep it
    /// with the key so the convergence passes of the step share one calculation.
    fn update_plane_of_array_irradiance(&mut self, conditions: &StepConditions) {
        let key = PlaneOfArrayKey {
            timestep: conditions.timestep,
            global_horizontal_irradiance_w_m2: conditions.global_horizontal_irradiance_w_m2,
            diffuse_horizontal_irradiance_w_m2: conditions.diffuse_horizontal_irradiance_w_m2,
            apparent_zenith: conditions.apparent_zenith_in_degrees,
            solar_azimuth: conditions.solar_azimuth_in_degrees,
        };
        if Some(key) != self.construction.plane_of_array_key {
            self.construction.plane_of_array_irradiance_w_m2 = plane_of_array_irradiance_w_m2(&PlaneOfArrayRequest {
                surface_tilt: self.construction.config.tilt,
                surface_azimuth: self.construction.config.azimuth,
                apparent_zenith: conditions.apparent_zenith_in_degrees,
                solar_azimuth: conditions.solar_azimuth_in_degrees,
                global_horizontal_irradiance_w_m2: conditions.global_horizontal_irradiance_w_m2,
                diffuse_horizontal_irradiance_w_m2: conditions.diffuse_horizontal_irradiance_w_m2,
            });
            self.construction.plane_of_array_key = Some(key);
        }
    }

    /// `SolarThermalSystem.operating_point`: this field's flow and supply at an inlet and an air temperature, with
    /// the step's cached plane-of-array irradiance.
    ///
    /// # Errors
    /// A refusal from the pump's or the curve's arithmetic.
    fn operating_point(
        &self,
        inlet_temperature_in_celsius: f64,
        ambient_temperature_in_celsius: f64,
    ) -> Result<PumpOperatingPoint, Refusal> {
        collector_operating_point(&CollectorOperatingPointRequest {
            pump: &self.construction.pump,
            curve: &self.construction.collector_curve,
            inlet_temperature_in_celsius,
            ambient_temperature_in_celsius,
            irradiance_in_watt_per_m2: self.construction.plane_of_array_irradiance_w_m2,
            area_m2: self.construction.area_m2,
        })
    }

    /// `SolarThermalSystem.sensor_temperature_at_start_of_step_in_celsius`: stagnation after a step the pump stood,
    /// else the outlet of the operating point at the inlet's start-of-step temperature. The saved state chooses.
    ///
    /// # Errors
    /// A refusal from the curve's square root or the operating point's arithmetic.
    fn sensor_temperature_at_start_of_step_in_celsius(
        &self,
        inlet_temperature_at_start_of_step_in_celsius: f64,
        ambient_temperature_in_celsius: f64,
    ) -> Result<f64, Refusal> {
        if !self.construction.state.saved.pump_ran {
            return self.construction.collector_curve.stagnation_temperature_in_celsius(&StagnationRequest {
                ambient_temperature_in_celsius,
                irradiance_in_watt_per_m2: self.construction.plane_of_array_irradiance_w_m2,
            });
        }
        let operating_point =
            self.operating_point(inlet_temperature_at_start_of_step_in_celsius, ambient_temperature_in_celsius)?;
        Ok(operating_point.supply_temperature_in_celsius)
    }

    /// The nine outputs' values, from the circuit, the sensor, the actual ratio and the step's irradiance.
    fn step_values(
        &self,
        circuit: FluidStream,
        sensor_temperature_at_start_of_step_in_celsius: f64,
        pump_actual_ratio: f64,
        pump_runs: bool,
    ) -> StepValues {
        let thermal_power_output_w = circuit.2;
        let thermal_energy_output_wh =
            thermal_energy_output_wh(thermal_power_output_w, self.construction.seconds_per_timestep);
        let electric_power_demand_solar_pump_w =
            pump_actual_ratio * pump_power_in_watt(pump_runs, self.construction.config.old_solar_pump);
        let water_temperature_output_deg_c = circuit.1;
        let mass_flow_output_kg_s = circuit.0;
        let solar_power_on_collector_w = self.construction.plane_of_array_irradiance_w_m2 * self.construction.area_m2;
        let collector_heat_loss_w = solar_power_on_collector_w - thermal_power_output_w;
        let solar_pump_heat_loss_w = electric_power_demand_solar_pump_w;
        StepValues {
            thermal_power_output_w,
            thermal_energy_output_wh,
            water_temperature_output_deg_c,
            mass_flow_output_kg_s,
            sensor_temperature_at_start_of_step_in_celsius,
            electric_power_demand_solar_pump_w,
            solar_power_on_collector_w,
            collector_heat_loss_w,
            solar_pump_heat_loss_w,
        }
    }

    /// `i_simulate`'s nine `set_output_value` calls, in Python's order.
    fn publish(&self, outputs: &mut Outputs, values: &StepValues) {
        outputs.set(self.outputs.thermal_power, values.thermal_power_output_w);
        outputs.set(self.outputs.thermal_energy, values.thermal_energy_output_wh);
        outputs.set(self.outputs.water_temperature, values.water_temperature_output_deg_c);
        outputs.set(self.outputs.water_mass_flow, values.mass_flow_output_kg_s);
        outputs.set(
            self.outputs.sensor_temperature_at_start_of_step,
            values.sensor_temperature_at_start_of_step_in_celsius,
        );
        outputs.set(self.outputs.electricity_consumption, values.electric_power_demand_solar_pump_w);
        outputs.set(self.outputs.solar_power_on_collector, values.solar_power_on_collector_w);
        outputs.set(self.outputs.collector_heat_loss, values.collector_heat_loss_w);
        outputs.set(self.outputs.solar_pump_heat_loss, values.solar_pump_heat_loss_w);
    }
}

/// The heat of one step in Wh: the power in W times the step length in s, over the joules of a watt hour.
pub fn thermal_energy_output_wh(thermal_power_output_w: f64, seconds_per_timestep: i64) -> f64 {
    thermal_power_output_w * seconds_per_timestep as f64 / JOULES_PER_WATT_HOUR
}
