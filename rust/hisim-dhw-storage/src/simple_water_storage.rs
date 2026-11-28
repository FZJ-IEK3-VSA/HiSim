//! The hot-water tank's step in plain Rust, mirroring `hisim/components/simple_water_storage.py`.
//!
//! [`DhwStorageTwin`] is the twin of `SimpleDHWStorage.i_save_state`, `i_restore_state` and `i_simulate`; it reads
//! the two charging coils, the household's draw and the picked surrounding temperature, solves the tap valve on the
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

/// `SimpleDHWStorage.TAP_SOLVE_TOLERANCE_IN_KELVIN`: the tap solve's largest accepted residual, in K.
pub const TAP_SOLVE_TOLERANCE_IN_KELVIN: f64 = 1e-10;

/// `SimpleDHWStorage.TAP_SOLVE_MAXIMUM_ITERATIONS`: the most evaluations inside the bracket before the solve fails.
pub const TAP_SOLVE_MAXIMUM_ITERATIONS: usize = 200;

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
/// Built once from the hand-over's attributes, which hold what Python's `build()` computed after `__init__`. The
/// surrounding temperature is not one of them: it is an input of the step.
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

impl DhwTankProperties {
    /// Read the tank's constants from the hand-over's attributes and check them as Python's `build()` does.
    ///
    /// The tap and mains temperatures are JSON integers in a hand-over; `Fields::f64` reads both kinds. A constant
    /// the node step cannot integrate with is refused once, here, instead of on every pass.
    ///
    /// # Errors
    /// A `ValueError` refusal naming a missing or mistyped attribute, or the hydronics refusal Python's
    /// `MixedNode.check_constants` raises for a loss coefficient, step length or heat capacity out of range.
    pub fn from_attributes(attributes: &Fields) -> Result<Self, Refusal> {
        let properties = Self {
            heat_capacity_in_joule_per_kelvin: attributes.f64("tank.heat_capacity_in_joule_per_kelvin")?,
            loss_coefficient_in_watt_per_kelvin: attributes.f64("tank.loss_coefficient_in_watt_per_kelvin")?,
            tap_temperature_in_celsius: attributes.f64("tank.tap_temperature_in_celsius")?,
            mains_water_temperature_in_celsius: attributes.f64("tank.mains_water_temperature_in_celsius")?,
            seconds_per_timestep: attributes.f64("tank.seconds_per_timestep")?,
        };
        hydronics::check_constants(
            properties.loss_coefficient_in_watt_per_kelvin,
            properties.seconds_per_timestep,
            properties.heat_capacity_in_joule_per_kelvin,
        )?;
        Ok(properties)
    }
}

hisim_twin::state_record! {
    /// The hot-water tank's state between steps (`DhwTankState`): its temperature at the start of the step.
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

/// The hot-water tank component's step: everything `i_simulate`, `i_save_state` and `i_restore_state` read and write.
#[derive(Debug, Clone)]
pub struct DhwStorageTwin {
    /// The tank's constants, built once from the hand-over.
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
    /// The one of the three surrounding-temperature inputs the hand-over names.
    surrounding_temperature_input: InputPort,
}

impl Twin for DhwStorageTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let attributes = &handover.attributes;
        let tank = DhwTankProperties::from_attributes(attributes)?;
        let installation_location = InstallationLocation::from_name(attributes.str("installation_location")?)?;
        let inputs = DhwStorageInputs::bind(handover)?;
        let surrounding_temperature_input =
            inputs.surrounding_temperature_input(handover.extra.str("surrounding_temperature_input")?)?;
        Ok(Self {
            tank,
            seconds_per_timestep: attributes.f64("seconds_per_timestep")?,
            installation_location,
            state: Memento::from_attributes(handover)?,
            inputs,
            outputs: DhwStorageOutputs::bind(handover)?,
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

    /// A recorded hand-over of this component: a 250 l tank in an unheated cellar at 900 s.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// The valve request of the Python docstring: 0.05 kg/s at 40 °C, mains water at 10 °C.
    fn valve_request(t_tank_c: f64) -> MixingValveRequest {
        MixingValveRequest { t_tank_c, t_warm_c: 40.0, t_cold_c: 10.0, demand_kg_per_s: 0.05 }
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

    /// A hand-over with the surrounding input of each location must read that input for the loss and send the loss to
    /// the output the location names; the other output stays 0.
    #[test]
    fn the_surrounding_temperature_and_the_loss_follow_the_installation_location() {
        let cases: &[(&str, &str, f64, bool)] = &[
            ("heated_zone", "IndoorAirTemperatureInCelsius", 22.0, true),
            ("unheated_space", "UnheatedCellarTemperatureInCelsius", 9.0, false),
            ("outdoors", "OutsideAirTemperatureInCelsius", -3.5, false),
        ];
        for (location, input_name, picked_temperature, into_heated_zone) in cases {
            let mut json: serde_json::Value = serde_json::from_str(EXAMPLE).expect("a hand-over");
            json["attributes"]["installation_location"] = serde_json::json!(location);
            json["surrounding_temperature_input"] = serde_json::json!(input_name);
            let handover = Handover::parse(&json.to_string()).expect("parses");
            let mut twin = DhwStorageTwin::from_handover(&handover).expect("builds");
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
}
