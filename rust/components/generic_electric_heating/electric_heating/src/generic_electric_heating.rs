//! `hisim/components/generic_electric_heating.py`: the whole `ElectricHeating` component in plain Rust.
//!
//! [`ElectricHeatingTwin`] mirrors `__init__`, `i_prepare_simulation`, `i_simulate`, `i_save_state` and
//! `i_restore_state` from the realized [`ElectricHeatingConfig`], the run's simulation parameters and the ports as
//! wired. The constructor derives the unbounded `ControllerLiftPump`, the maximal electric power, the maximal hot-water
//! supply temperature and the step length; it reads no scalar attributes, state paths, state kinds or class extras.
//! `i_prepare_simulation` is `pass`, the heater keeps no state, and `get_state`/`set_state` are empty for debugging.
//!
//! Python's expressions keep their order, including its `min` from [`hisim_component::numbers::py_min`]. The hot-water
//! arithmetic of `hisim/hydronics.py` comes from the shared `hisim-hydronics` crate. The component's cost and KPI
//! reports stay Python's, and `logging.debug` is not ported.

use hisim_component::numbers::{py_float_repr, py_min};
use hisim_component::{Component, Fields, Handover, Outputs, Refusal, SimulationParameters, StateValue, Step};
use hisim_hydronics::engine::{
    capped_hot_water_supply_temperature_c, fluid_stream_carrying, fluid_stream_idle, FluidStream, JOULES_PER_WATT_HOUR,
};

use crate::dual_circuit_system::{DiverterValve, DualCircuitHotWater, HeatingMode};
use crate::ports::{read, Ports};
use crate::pumps::{ControllerLiftPump, ControllerLiftPumpRequest};

/// `ElectricHeatingConfig`: the realized fields of the configuration class, read as the types it declares.
///
/// Python's reader has decoded the configuration, resolved every sized field and validated the identity before the
/// hand-over was written. The component therefore reads no component identity and repeats none of that validation.
#[derive(Debug, Clone, PartialEq)]
pub struct ElectricHeatingConfig {
    /// `with_domestic_hot_water_preparation`: whether the heater declares its three DHW inputs.
    pub with_domestic_hot_water_preparation: bool,
    /// `device_co2_footprint_in_kg`: the optional CO2 footprint of the investment, in kg.
    pub device_co2_footprint_in_kg: Option<f64>,
    /// `investment_costs_in_euro`: the optional investment cost, in Euro.
    pub investment_costs_in_euro: Option<f64>,
    /// `lifetime_in_years`: the optional lifetime, in years.
    pub lifetime_in_years: Option<f64>,
    /// `maintenance_costs_in_euro_per_year`: the optional yearly maintenance cost, in Euro.
    pub maintenance_costs_in_euro_per_year: Option<f64>,
    /// `subsidy_as_percentage_of_investment_costs`: the optional subsidy, in percent.
    pub subsidy_as_percentage_of_investment_costs: Option<f64>,
    /// `maximum_electric_power_w`: the resolved electric and thermal cap, in W.
    pub maximum_electric_power_w: f64,
    /// `maximal_dhw_supply_temperature_in_celsius`: the thermostat's highest supply, in °C.
    pub maximal_dhw_supply_temperature_in_celsius: f64,
}

impl ElectricHeatingConfig {
    /// Read the realized configuration in the dataclass's field order, each field as the type it declares.
    ///
    /// # Errors
    /// A `ValueError` refusal for a missing or mistyped field, as `Fields` gives it.
    pub fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        Ok(Self {
            with_domestic_hot_water_preparation: fields.bool("with_domestic_hot_water_preparation")?,
            device_co2_footprint_in_kg: fields.optional_f64("device_co2_footprint_in_kg")?,
            investment_costs_in_euro: fields.optional_f64("investment_costs_in_euro")?,
            lifetime_in_years: fields.optional_f64("lifetime_in_years")?,
            maintenance_costs_in_euro_per_year: fields.optional_f64("maintenance_costs_in_euro_per_year")?,
            subsidy_as_percentage_of_investment_costs: fields
                .optional_f64("subsidy_as_percentage_of_investment_costs")?,
            maximum_electric_power_w: fields.f64_or_nan("maximum_electric_power_w")?,
            maximal_dhw_supply_temperature_in_celsius: fields
                .f64_or_nan("maximal_dhw_supply_temperature_in_celsius")?,
        })
    }
}

/// What `ElectricHeating.__init__` derives from its realized configuration and the run's parameters.
#[derive(Debug, Clone, PartialEq)]
pub struct ElectricHeatingConstruction {
    /// `self.config`: the realized configuration the step computes with.
    pub config: ElectricHeatingConfig,
    /// `my_simulation_parameters.seconds_per_timestep`: the step length, in s, a Python `int`.
    pub seconds_per_timestep: i64,
    /// `self.hot_water_pump`: a controller-lift pump with no smallest and no largest flow.
    pub hot_water_pump: ControllerLiftPump,
}

impl ElectricHeatingConstruction {
    /// `ElectricHeating.__init__`: keep the configuration and step length, and build the hot-water circuit's pump.
    ///
    /// # Errors
    /// A `ValueError` refusal if the pump's default bounds fail their check; Python's defaults pass.
    pub fn from_config(config: ElectricHeatingConfig, parameters: &SimulationParameters) -> Result<Self, Refusal> {
        Ok(Self {
            config,
            seconds_per_timestep: parameters.seconds_per_timestep,
            hot_water_pump: ControllerLiftPump::new()?,
        })
    }
}

/// `SpaceHeatingDelivery`: the heat an electric heater delivers to the rooms in one step.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SpaceHeatingDelivery {
    /// `power_in_watt`: the heat flow into the rooms, in W.
    pub power_in_watt: f64,
    /// `energy_in_watt_hour`: the heat of the step, in Wh.
    pub energy_in_watt_hour: f64,
}

/// The keyword-only values of `ElectricHeating.hot_water_circuit`.
#[derive(Debug, Clone, Copy)]
struct HotWaterCircuitRequest<'a> {
    /// `return_temperature_in_celsius`: the tank's step mean, in °C.
    return_temperature_in_celsius: f64,
    /// `lift_in_kelvin`: the lift the controller asks for, in K.
    lift_in_kelvin: f64,
    /// `supply_temperature_set_in_celsius`: the controller's supply aim, in °C.
    supply_temperature_set_in_celsius: f64,
    /// `maximal_supply_temperature_in_celsius`: the heater's maximal supply, in °C.
    maximal_supply_temperature_in_celsius: f64,
    /// `maximal_power_in_watt`: the resolved electric and thermal cap, in W.
    maximal_power_in_watt: f64,
    /// `pump`: the heater's unbounded controller-lift pump.
    pump: &'a ControllerLiftPump,
}

/// `ElectricHeating` as a whole Rust component: its configuration, step length, pump and wired ports.
#[derive(Debug, Clone)]
pub struct ElectricHeatingTwin {
    /// `self.config`: the realized configuration whose two numeric fields the step reads.
    pub config: ElectricHeatingConfig,
    /// `self.my_simulation_parameters.seconds_per_timestep`: the step length, in s.
    pub seconds_per_timestep: i64,
    /// `self.hot_water_pump`: built once by `__init__`, without flow bounds.
    pub hot_water_pump: ControllerLiftPump,
    /// The ports as wired, bound to their positions once.
    pub ports: Ports,
}

impl ElectricHeatingTwin {
    /// `ElectricHeating.REGULATION_LIFT_AT_FULL_POWER_IN_KELVIN`: the lift that draws the maximal power, 100 K.
    pub const REGULATION_LIFT_AT_FULL_POWER_IN_KELVIN: f64 = 100.0;

    /// `i_prepare_simulation`: Python's `pass`; the heater prepares nothing beyond its constructor.
    fn i_prepare_simulation() {}

    /// `i_simulate`: heat the rooms and the hot water as the controller's mode asks, and publish heat and electricity.
    ///
    /// A forced convergence pass returns before it reads an input and publishes nothing. A NaN fails each comparison,
    /// as it does in Python, so it passes the lift checks and runs through the arithmetic into the outputs.
    ///
    /// # Errors
    /// A `Refusal` wherever Python's step raises: an unknown mode, a bad lift, a set temperature above the maximum,
    /// a missing set-temperature input, a hot-water charge that leaves no power, or a negative mass flow.
    fn i_simulate(&self, step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        if step.force_convergence {
            return Ok(());
        }
        let heating_mode = HeatingMode::from_value(read(self.ports.inputs.heating_mode, inputs))?;
        let hot_water = if DiverterValve::CHARGING_MODES.contains(&heating_mode) {
            self.hot_water_circuit_of_step(inputs, step.timestep)?
        } else if matches!(heating_mode, HeatingMode::SpaceHeating | HeatingMode::Off) {
            fluid_stream_idle(DualCircuitHotWater::return_temperature_in_celsius(
                inputs,
                self.ports.return_temperature_channel(),
            ))
        } else {
            return Err(Refusal::value_error("Unknown heating mode"));
        };
        let space_heating = self.space_heating_delivery(inputs, heating_mode, hot_water.2)?;
        self.publish_heat(outputs, &space_heating, hot_water);
        Ok(())
    }

    /// `hot_water_circuit_of_step`: read and check the controller's lift, then build the charging circuit.
    ///
    /// Python evaluates the return temperature before the set-temperature input; on a heater without hot-water
    /// preparation the latter attribute is absent and its read raises an `AttributeError` after the lift check.
    ///
    /// # Errors
    /// A `ValueError` refusal for a negative or implausible lift, an `AttributeError` refusal without the DHW input,
    /// and every refusal of [`Self::hot_water_circuit`].
    fn hot_water_circuit_of_step(&self, inputs: &[f64], timestep: i64) -> Result<FluidStream, Refusal> {
        let lift_in_kelvin = read(self.ports.inputs.delta_temperature_for_dhw, inputs);
        Self::_check_delta_temperature(lift_in_kelvin, timestep)?;
        let return_temperature_in_celsius =
            DualCircuitHotWater::return_temperature_in_celsius(inputs, self.ports.return_temperature_channel());
        let hot_water_inputs = self.ports.hot_water_inputs.ok_or_else(Self::missing_set_temperature_refusal)?;
        let supply_temperature_set_in_celsius =
            read(hot_water_inputs.supply_temperature_set_for_dhw_in_celsius, inputs);
        Self::hot_water_circuit(&HotWaterCircuitRequest {
            return_temperature_in_celsius,
            lift_in_kelvin,
            supply_temperature_set_in_celsius,
            maximal_supply_temperature_in_celsius: self.config.maximal_dhw_supply_temperature_in_celsius,
            maximal_power_in_watt: self.config.maximum_electric_power_w,
            pump: &self.hot_water_pump,
        })
    }

    /// `space_heating_delivery`: the building's demand, or the power the hot water leaves, in W and Wh.
    ///
    /// A negative demand is refused no heat before the parallel mode checks the available power; a NaN demand fails
    /// that comparison and passes into Python's `min`. The energy cap is the available power over the step, evaluated
    /// as `power * seconds / JOULES_PER_WATT_HOUR`.
    ///
    /// # Errors
    /// A `ValueError` refusal when the hot water takes the whole maximal power in parallel mode.
    fn space_heating_delivery(
        &self,
        inputs: &[f64],
        heating_mode: HeatingMode,
        hot_water_power_in_watt: f64,
    ) -> Result<SpaceHeatingDelivery, Refusal> {
        if !matches!(heating_mode, HeatingMode::SpaceHeating | HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel) {
            return Ok(SpaceHeatingDelivery { power_in_watt: 0.0, energy_in_watt_hour: 0.0 });
        }
        let demand_in_watt = read(self.ports.inputs.theoretical_thermal_building_power, inputs);
        let demand_in_watt_hour = read(self.ports.inputs.theoretical_thermal_building_energy, inputs);
        if demand_in_watt < 0.0 {
            return Ok(SpaceHeatingDelivery { power_in_watt: 0.0, energy_in_watt_hour: 0.0 });
        }
        if heating_mode == HeatingMode::SpaceHeating {
            return Ok(SpaceHeatingDelivery {
                power_in_watt: demand_in_watt,
                energy_in_watt_hour: demand_in_watt_hour,
            });
        }
        let maximum_electric_power_in_watt = self.config.maximum_electric_power_w;
        let available_electric_load_in_watt = maximum_electric_power_in_watt - hot_water_power_in_watt;
        if available_electric_load_in_watt <= 0.0 {
            return Err(Refusal::value_error(format!(
                "Electric load for DHW {}W is equal or higher than maximal electric load {}. ",
                py_float_repr(hot_water_power_in_watt),
                py_float_repr(maximum_electric_power_in_watt)
            )));
        }
        let seconds = self.seconds_per_timestep as f64;
        Ok(SpaceHeatingDelivery {
            power_in_watt: py_min(demand_in_watt, available_electric_load_in_watt),
            energy_in_watt_hour: py_min(
                demand_in_watt_hour,
                available_electric_load_in_watt * seconds / JOULES_PER_WATT_HOUR,
            ),
        })
    }

    /// `publish_heat`: the hot water's heat, supply and flow, the rooms' heat, and each as electricity again.
    fn publish_heat(&self, outputs: &mut Outputs, space_heating: &SpaceHeatingDelivery, hot_water: FluidStream) {
        let (mass_flow_kg_per_s, t_supply_c, power_w) = hot_water;
        let seconds = self.seconds_per_timestep as f64;
        let hot_water_energy_in_watt_hour = power_w * seconds / JOULES_PER_WATT_HOUR;
        outputs.set(self.ports.outputs.thermal_output_power_dhw, power_w);
        outputs.set(self.ports.outputs.thermal_output_energy_dhw, hot_water_energy_in_watt_hour);
        outputs.set(self.ports.outputs.water_output_temperature_dhw, t_supply_c);
        outputs.set(self.ports.outputs.water_mass_flow_dhw_output, mass_flow_kg_per_s);
        outputs.set(self.ports.outputs.thermal_output_power_sh, space_heating.power_in_watt);
        outputs.set(self.ports.outputs.thermal_output_energy_sh, space_heating.energy_in_watt_hour);
        outputs.set(self.ports.outputs.electric_output_power_sh, space_heating.power_in_watt);
        outputs.set(self.ports.outputs.electric_output_energy_sh, space_heating.energy_in_watt_hour);
        outputs.set(self.ports.outputs.electric_output_power_dhw, power_w);
        outputs.set(self.ports.outputs.electric_output_energy_dhw, hot_water_energy_in_watt_hour);
    }

    /// `_check_delta_temperature`: refuse a negative lift or one above the 100 K regulation lift, naming the step.
    ///
    /// # Errors
    /// A `ValueError` refusal with Python's two messages; a NaN fails both comparisons and passes.
    fn _check_delta_temperature(delta_temperature: f64, timestep: i64) -> Result<(), Refusal> {
        if delta_temperature < 0.0 {
            return Err(Refusal::value_error(format!(
                "Delta temperature is {} °Cbut it should not be negative because electric heating cannot provide cooling. Please check your electric heating controller.",
                py_float_repr(delta_temperature)
            )));
        }
        if delta_temperature > Self::REGULATION_LIFT_AT_FULL_POWER_IN_KELVIN {
            return Err(Refusal::value_error(format!(
                "Delta temperature is {} °C in timestep {}.This is way too high. ",
                py_float_repr(delta_temperature),
                timestep
            )));
        }
        Ok(())
    }

    /// `hot_water_circuit`: regulate the power by the lift, run the pump, cap the supply and carry the heat.
    ///
    /// # Errors
    /// A `SetTemperatureAboveMaximumError` refusal, a `NegativeMassFlowError` refusal, or a `ZeroDivisionError`
    /// refusal where Python's pump divides by zero.
    fn hot_water_circuit(request: &HotWaterCircuitRequest<'_>) -> Result<FluidStream, Refusal> {
        if request.lift_in_kelvin <= 0.0 {
            return Ok(fluid_stream_idle(request.return_temperature_in_celsius));
        }
        let regulated_power_in_watt =
            Self::regulated_power_in_watt(request.maximal_power_in_watt, request.lift_in_kelvin);
        let pumped = request.pump.operating_point(&ControllerLiftPumpRequest {
            heat_power_in_watt: regulated_power_in_watt,
            return_temperature_in_celsius: request.return_temperature_in_celsius,
            lift_to_supply_set_temperature_in_kelvin: request.lift_in_kelvin,
        })?;
        let mass_flow_in_kg_per_second = pumped.mass_flow_in_kg_per_second;
        let supply_temperature_in_celsius = Self::capped_supply_temperature(
            pumped.supply_temperature_in_celsius,
            request.return_temperature_in_celsius,
            request.maximal_supply_temperature_in_celsius,
            request.supply_temperature_set_in_celsius,
        )?;
        fluid_stream_carrying(
            mass_flow_in_kg_per_second,
            supply_temperature_in_celsius,
            request.return_temperature_in_celsius,
        )
    }

    /// `min(P_max * lift / 100 K, P_max)`: the power the heater regulates from the lift, in W.
    ///
    /// Python's `min` keeps the first argument on a tie and returns it when the second is a NaN.
    pub fn regulated_power_in_watt(maximal_power_in_watt: f64, lift_in_kelvin: f64) -> f64 {
        py_min(
            maximal_power_in_watt * lift_in_kelvin / Self::REGULATION_LIFT_AT_FULL_POWER_IN_KELVIN,
            maximal_power_in_watt,
        )
    }

    /// `hydronics.capped_hot_water_supply_temperature_c`, with Python's spelling of the refusal's unit.
    ///
    /// The shared hydronics crate computes the cap and the refusal, but writes `degC` where Python writes `°C`;
    /// translating only that unit keeps the shared arithmetic and gives Python's exact message.
    ///
    /// # Errors
    /// A `SetTemperatureAboveMaximumError` refusal when the set supply lies above the maximal supply.
    fn capped_supply_temperature(
        unthrottled_supply_c: f64,
        return_c: f64,
        maximal_supply_c: f64,
        set_supply_c: f64,
    ) -> Result<f64, Refusal> {
        capped_hot_water_supply_temperature_c(unthrottled_supply_c, return_c, maximal_supply_c, set_supply_c).map_err(
            |refusal| {
                let message = refusal.message.replace("degC", "°C");
                Refusal::new(&refusal.class_name, message)
            },
        )
    }

    /// The `AttributeError` of a hot-water mode on a heater that declares no set-temperature input.
    fn missing_set_temperature_refusal() -> Refusal {
        Refusal::new(
            "AttributeError",
            "'ElectricHeating' object has no attribute 'supply_temperature_set_for_dhw_in_celsius_channel'",
        )
    }
}

/// The post-processing methods, `Component`'s refusing defaults until the twin ports its class's own (bead
/// 4fhq.37.3).
impl hisim_postprocessing::ComponentKpis for ElectricHeatingTwin {}

impl Component for ElectricHeatingTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let parameters = handover.parameters()?;
        let config = ElectricHeatingConfig::from_fields(&handover.config)?;
        let construction = ElectricHeatingConstruction::from_config(config, parameters)?;
        let ports = Ports::bind(handover, construction.config.with_domestic_hot_water_preparation)?;
        Self::i_prepare_simulation();
        Ok(Self {
            config: construction.config,
            seconds_per_timestep: construction.seconds_per_timestep,
            hot_water_pump: construction.hot_water_pump,
            ports,
        })
    }

    fn simulate(&mut self, step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        self.i_simulate(step, inputs, outputs)
    }

    fn save_state(&mut self) {}

    fn restore_state(&mut self) {}

    fn get_state(&self) -> Vec<(String, StateValue)> {
        Vec::new()
    }

    fn set_state(&mut self, _path: &str, _value: &StateValue) -> Result<(), Refusal> {
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    //! Unit tests of the laws the electric heater implements: the power regulated from the lift, the heat a pumped
    //! and throttled hot-water circuit carries, the demand clamped to the power the hot water leaves, the energy of
    //! a step, the branch each edge input takes, and every refusal with Python's class and message.
    //!
    //! Whether the twin gives Python's bits is the harness's question: `tests/rust_twins/test_electric_heating.py`
    //! steps the same cases against Python and the twin live and replays recorded traces. No test here holds a number
    //! printed by Python. Expected values follow from laws written out in the tests, from round inputs; the fixed
    //! external values (water's `c`, the joules of a watt hour, the 100 K full-load lift, the 80 °C thermostat and
    //! Python's message wording) carry their source on their line.
    //!
    //! `tests/handover_example.json` is a recorded whole-component hand-over. Tests change its configuration and run
    //! parameters with `serde_json::Value` and read outputs by their declared names.

    use super::*;
    use hisim_component::numbers::py_float_repr;
    use serde_json::{json, Value};

    /// Water's specific heat, in J/(kg K).
    const WATER_C: f64 = 4180.0; // source: hisim/hydronics.py, Water.SPECIFIC_HEAT_J_PER_KG_K
    /// Joules in one watt hour.
    const JOULES_PER_WH: f64 = 3600.0; // source: hisim/hydronics.py, UnitConversion.JOULES_PER_WATT_HOUR
    /// The lift at which the hot-water side draws the maximal power, in K.
    const FULL_LOAD_LIFT_IN_K: f64 = 100.0; // source: hisim/components/generic_electric_heating.py, ElectricHeating.REGULATION_LIFT_AT_FULL_POWER_IN_KELVIN
    /// The thermostat's usual maximal hot-water supply, in °C.
    const MAXIMAL_SUPPLY_C: f64 = 80.0; // source: hisim/components/generic_electric_heating.py, ElectricHeatingConfig.maximal_dhw_supply_temperature_in_celsius
    /// The example hand-over's step length, in s, from the run's simulation parameters.
    const STEP_SECONDS: i64 = 900; // source: tests/handover_example.json, simulation_parameters.seconds_per_timestep
    /// A round maximal power in W: 0.02 kg/s of water over the 100 K full-load lift carries 0.02 * 4180 * 100.
    const POWER_IN_W: f64 = 0.02 * WATER_C * FULL_LOAD_LIFT_IN_K;
    /// The flow of that power at any lift, in kg/s: the lift cancels between regulation and pump.
    const FLOW_IN_KG_PER_S: f64 = POWER_IN_W / (WATER_C * FULL_LOAD_LIFT_IN_K);
    /// An ordinary hot-water circuit's return, in °C.
    const DHW_RETURN_C: f64 = 50.0;
    /// The controller's ordinary lift, in K.
    const DHW_LIFT_IN_K: f64 = 25.0;
    /// The controller's ordinary supply aim, in °C: the return plus the lift.
    const DHW_SET_C: f64 = DHW_RETURN_C + DHW_LIFT_IN_K;
    /// An ordinary building demand, in W.
    const DEMAND_IN_W: f64 = 2000.0;
    /// An ordinary building energy demand, in Wh.
    const DEMAND_IN_WH: f64 = 450.0;

    /// A recorded whole hand-over of the electric heater, with hot-water preparation.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// The recorded hand-over as a JSON value, for a test to change its configuration, parameters or ports.
    fn example_json() -> Value {
        serde_json::from_str(EXAMPLE).expect("the example parses")
    }

    /// Build a hand-over of the example's shape for one realized configuration and run step length.
    ///
    /// The top-level step length stays the example's 900 s: a whole component reads the run's parameters instead.
    fn configured_value(with_hot_water: bool, power_in_w: f64, seconds: i64, max_supply_c: f64) -> Value {
        let mut value = example_json();
        value["config"]["with_domestic_hot_water_preparation"] = json!(with_hot_water);
        value["config"]["maximum_electric_power_w"] = json!(power_in_w);
        value["config"]["maximal_dhw_supply_temperature_in_celsius"] = json!(max_supply_c);
        value["simulation_parameters"]["seconds_per_timestep"] = json!(seconds);
        if !with_hot_water {
            let common = value["input_names"].as_array().expect("input names")[..4].to_vec();
            value["input_names"] = json!(common);
            value["connected_inputs"] = json!([true, true, true, true]);
        }
        value
    }

    /// The ordinary round hand-over: 8360 W, a 900 s step, an 80 °C cap and hot-water preparation.
    fn ordinary_value() -> Value {
        configured_value(true, POWER_IN_W, STEP_SECONDS, MAXIMAL_SUPPLY_C)
    }

    /// Parse one hand-over value into the shared reader's strict record.
    fn handover(value: &Value) -> Handover {
        Handover::parse(&value.to_string()).expect("a hand-over")
    }

    /// Inputs by field name, in the hand-over's order; a later entry overrides an earlier one of the same name.
    /// Names the hand-over does not declare are left out, as a twin of the whole component leaves them out.
    fn inputs_of(handover: &Handover, overrides: &[(&str, f64)]) -> Vec<f64> {
        let mut inputs = vec![0.0; handover.input_names.len()];
        for (name, value) in [
            ("HeatingMode", 3.0),
            ("DeltaTemperatureNeededForDHW", DHW_LIFT_IN_K),
            ("TheoreticalHeatingDemand", DEMAND_IN_W),
            ("TheoreticalHeatingEnergyDemand", DEMAND_IN_WH),
            ("SupplyTemperatureSetForDHWInCelsius", DHW_SET_C),
            ("WaterInputTemperatureDhw", DHW_RETURN_C),
            ("WaterInputMassFlowRateReturningDhw", 0.0),
        ] {
            if let Some(index) = handover.input_names.iter().position(|candidate| candidate == name) {
                inputs[index] = value;
            }
        }
        for &(name, value) in overrides {
            let index = handover.input_names.iter().position(|candidate| candidate == name).expect("declared input");
            inputs[index] = value;
        }
        inputs
    }

    /// One call of the component's step, with its outputs in the hand-over's order.
    fn outputs_of(
        value: &Value,
        timestep: i64,
        overrides: &[(&str, f64)],
    ) -> Result<(Handover, Vec<Option<f64>>), Refusal> {
        let handover = handover(value);
        let mut twin = ElectricHeatingTwin::from_handover(&handover).expect("builds");
        let mut outputs = Outputs::new(handover.output_names.len());
        twin.simulate(Step { timestep, force_convergence: false }, &inputs_of(&handover, overrides), &mut outputs)?;
        Ok((handover, outputs.values().to_vec()))
    }

    /// The value of one output of an unforced step.
    fn value_of(handover: &Handover, outputs: &[Option<f64>], name: &str) -> f64 {
        let index = handover.output_names.iter().position(|candidate| candidate == name).expect("declared output");
        outputs[index].expect("set in an unforced step")
    }

    /// The refusal one call of the component's step gives.
    fn refusal_of(value: &Value, timestep: i64, overrides: &[(&str, f64)]) -> Refusal {
        outputs_of(value, timestep, overrides).expect_err("a refusal")
    }

    /// A refusal must carry Python's exception class and its whole message.
    fn assert_refusal(refusal: Refusal, class_name: &str, message: &str) {
        assert_eq!(refusal.class_name, class_name, "{refusal}");
        assert_eq!(refusal.message, message, "{refusal}");
    }

    /// Two floats agree bit for bit, or both are NaN: for a property of Python's order of operations.
    fn assert_same_bits(got: f64, expected: f64, what: &str) {
        if expected.is_nan() || got.is_nan() {
            assert!(got.is_nan() && expected.is_nan(), "{what}: {got:?} against {expected:?}");
        } else {
            assert_eq!(got.to_bits(), expected.to_bits(), "{what}: {got:?} against {expected:?}");
        }
    }

    /// The electric heater's pump, unbounded as `__init__` builds it.
    fn unbounded_pump() -> ControllerLiftPump {
        ControllerLiftPump::new().expect("the default bounds are valid")
    }

    /// The round inputs of one hot-water circuit, for a test to vary.
    #[derive(Debug, Clone, Copy)]
    struct CircuitInputs {
        return_c: f64,
        lift_in_k: f64,
        set_c: f64,
        max_supply_c: f64,
        power_in_w: f64,
    }

    impl CircuitInputs {
        /// The ordinary charge: a 50 °C return, a 25 K lift, a 75 °C set, an 80 °C cap and 8360 W maximal power.
        fn ordinary() -> Self {
            Self {
                return_c: DHW_RETURN_C,
                lift_in_k: DHW_LIFT_IN_K,
                set_c: DHW_SET_C,
                max_supply_c: MAXIMAL_SUPPLY_C,
                power_in_w: POWER_IN_W,
            }
        }
    }

    /// One call of the hot-water circuit on its keyword-only values, with the unbounded pump.
    fn circuit(inputs: CircuitInputs, pump: &ControllerLiftPump) -> Result<FluidStream, Refusal> {
        ElectricHeatingTwin::hot_water_circuit(&HotWaterCircuitRequest {
            return_temperature_in_celsius: inputs.return_c,
            lift_in_kelvin: inputs.lift_in_k,
            supply_temperature_set_in_celsius: inputs.set_c,
            maximal_supply_temperature_in_celsius: inputs.max_supply_c,
            maximal_power_in_watt: inputs.power_in_w,
            pump,
        })
    }

    /// A constructor that defaulted the resolved power or supply cap, read the hand-over's top-level step length
    /// instead of the run's parameters, bound hot-water ports without a tank, or kept state between steps would
    /// publish the heat of another appliance or another step.
    #[test]
    fn the_constructor_takes_the_configuration_step_length_and_ports_from_the_handover() {
        let parsed = handover(&configured_value(true, POWER_IN_W, 60, MAXIMAL_SUPPLY_C));
        assert_eq!(parsed.parameters().expect("parameters").seconds_per_timestep, 60);
        assert_eq!(parsed.seconds_per_timestep, STEP_SECONDS);
        let mut twin = ElectricHeatingTwin::from_handover(&parsed).expect("builds");
        assert_eq!(twin.seconds_per_timestep, 60);
        assert_eq!(twin.config.maximum_electric_power_w, POWER_IN_W);
        assert_eq!(twin.config.maximal_dhw_supply_temperature_in_celsius, MAXIMAL_SUPPLY_C);
        assert!(twin.config.with_domestic_hot_water_preparation);
        assert_eq!(twin.hot_water_pump, unbounded_pump());
        assert!(twin.ports.hot_water_inputs.is_some());
        assert!(twin.get_state().is_empty());
        twin.set_state("any.path", &StateValue::Float(1.0)).expect("ignores the given value");
        twin.save_state();
        twin.restore_state();
        assert!(twin.get_state().is_empty());
        let without = handover(&configured_value(false, POWER_IN_W, STEP_SECONDS, MAXIMAL_SUPPLY_C));
        let no_tank = ElectricHeatingTwin::from_handover(&without).expect("builds");
        assert!(no_tank.ports.hot_water_inputs.is_none());
        assert!(no_tank.ports.return_temperature_channel().is_none());
    }

    /// A whole component needs the run's parameters: a hand-over written for a twin of the step must be refused, not
    /// built with a default step length that would book the wrong energy.
    #[test]
    fn a_handover_without_simulation_parameters_is_refused() {
        let mut value = ordinary_value();
        value.as_object_mut().expect("a hand-over object").remove("simulation_parameters");
        let refusal = ElectricHeatingTwin::from_handover(&handover(&value)).expect_err("no parameters");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("simulation_parameters"), "{refusal}");
    }

    /// A forced convergence pass returns before it reads an input: even an invalid mode leaves every output unset,
    /// and the next ordinary step still publishes all ten. A pass that read an input or cleared the outputs would
    /// break the convergence iteration.
    #[test]
    fn a_forced_pass_publishes_nothing() {
        let parsed = handover(&ordinary_value());
        let mut twin = ElectricHeatingTwin::from_handover(&parsed).expect("builds");
        let mut outputs = Outputs::new(parsed.output_names.len());
        let forced = inputs_of(&parsed, &[("HeatingMode", 4.0)]);
        twin.simulate(Step { timestep: 0, force_convergence: true }, &forced, &mut outputs)
            .expect("the pass returns before the mode");
        assert!(outputs.values().iter().all(Option::is_none));
        twin.simulate(Step { timestep: 1, force_convergence: false }, &inputs_of(&parsed, &[]), &mut outputs)
            .expect("an ordinary step");
        assert!(outputs.values().iter().all(Option::is_some));
    }

    /// The hot-water power is `min(P_max * lift / 100 K, P_max)`: a 25 K lift draws a quarter, a 100 K lift the
    /// stated full-load value, a higher lift no more than it. A negative maximal power keeps Python's `min` of the
    /// two, and a NaN or subnormal lift takes the branch Python's comparisons give. A regulation that divided by
    /// the lift, capped with Rust's `min`, or refused a NaN would deliver the wrong power at part load.
    #[test]
    fn the_regulated_power_is_a_quarter_at_25_k_and_full_at_100_k() {
        assert_eq!(ElectricHeatingTwin::REGULATION_LIFT_AT_FULL_POWER_IN_KELVIN, FULL_LOAD_LIFT_IN_K);
        for (lift, expected) in
            [(0.0, 0.0), (25.0, 1500.0), (50.0, 3000.0), (100.0, 6000.0), (150.0, 6000.0), (f64::INFINITY, 6000.0)]
        {
            assert_eq!(ElectricHeatingTwin::regulated_power_in_watt(6000.0, lift), expected, "power at {lift} K");
        }
        // A lift just below the full-load one is still part load: the power is the same linear law, not the cap.
        let near_full = 99.999999;
        assert_same_bits(
            ElectricHeatingTwin::regulated_power_in_watt(6000.0, near_full),
            6000.0 * near_full / FULL_LOAD_LIFT_IN_K,
            "a lift just below full load",
        );
        // Python's `min` keeps the smaller of the two for a negative cap: min(-250, -1000) = -1000.
        assert_eq!(ElectricHeatingTwin::regulated_power_in_watt(-1000.0, 25.0), -1000.0);
        // A NaN lift fails both comparisons and is the first argument of `min`, so it passes into the circuit.
        assert!(ElectricHeatingTwin::regulated_power_in_watt(6000.0, f64::NAN).is_nan());
        assert!(ElectricHeatingTwin::regulated_power_in_watt(f64::NAN, 25.0).is_nan());
        // -0.0 is a lift of zero and keeps its sign; a subnormal lift takes the ordinary part-load branch.
        assert_same_bits(ElectricHeatingTwin::regulated_power_in_watt(6000.0, -0.0), -0.0, "a signed zero lift");
        let subnormal = f64::from_bits(1);
        assert_same_bits(
            ElectricHeatingTwin::regulated_power_in_watt(6000.0, subnormal),
            6000.0 * subnormal / FULL_LOAD_LIFT_IN_K,
            "a subnormal lift",
        );
    }

    /// Python writes `P_max * lift / 100 K` as a multiplication followed by a division: at 8360 W and 33 K that
    /// product-then-quotient is one ULP above `P_max / 100 K * lift`. A regrouped expression would give Python's
    /// other bits, which the harness compares live.
    #[test]
    fn the_regulated_power_keeps_pythons_operation_order() {
        let power = 8360.0;
        let lift = 33.0;
        let python_order = power * lift / FULL_LOAD_LIFT_IN_K;
        let regrouped = power / FULL_LOAD_LIFT_IN_K * lift;
        assert_ne!(python_order, regrouped, "the two orders must give different bits");
        assert_same_bits(ElectricHeatingTwin::regulated_power_in_watt(power, lift), python_order, "regulated power");
    }

    /// The circuit's heat is what its water carries, `m c (T_sup - T_ret)`: an 8360 W heater asked for a 25 K lift
    /// regulates 2090 W, pumps 2090 / (4180 * 25) = 0.02 kg/s and supplies 75 °C from a 50 °C return. Capping the
    /// set temperature at 70 °C, or reading a warmer tank, lowers the supply and the heat but not the flow; at the
    /// full 100 K lift the heat equals the stated 8360 W. A circuit that regulated after pumping, capped the flow,
    /// or booked the regulated power instead of the carried heat would break the tank's heat balance.
    #[test]
    fn the_hot_water_circuit_delivers_what_its_throttled_flow_carries() {
        assert_eq!(FLOW_IN_KG_PER_S, 0.02);
        let pump = unbounded_pump();
        let regulated = POWER_IN_W * DHW_LIFT_IN_K / FULL_LOAD_LIFT_IN_K; // 2090 W
        assert_eq!(regulated, 2090.0);
        let uncapped = circuit(CircuitInputs::ordinary(), &pump).expect("a positive flow");
        assert_same_bits(uncapped.0, regulated / (WATER_C * DHW_LIFT_IN_K), "flow");
        assert_eq!(uncapped.0, FLOW_IN_KG_PER_S);
        assert_eq!(uncapped.1, DHW_SET_C);
        assert_same_bits(uncapped.2, uncapped.0 * WATER_C * (uncapped.1 - DHW_RETURN_C), "carried heat");
        assert_eq!(uncapped.2, regulated);

        let capped =
            circuit(CircuitInputs { set_c: 70.0, ..CircuitInputs::ordinary() }, &pump).expect("a capped charge");
        assert_eq!(capped.0, FLOW_IN_KG_PER_S);
        assert_eq!(capped.1, 70.0);
        assert_same_bits(capped.2, capped.0 * WATER_C * (70.0 - DHW_RETURN_C), "heat at 70 °C");
        assert!(capped.2 < uncapped.2, "a lower supply carries less heat");

        let warmer_tank =
            circuit(CircuitInputs { return_c: 60.0, ..CircuitInputs::ordinary() }, &pump).expect("a warmer tank");
        assert_eq!(warmer_tank.0, FLOW_IN_KG_PER_S);
        assert_eq!(warmer_tank.1, DHW_SET_C);
        assert_same_bits(warmer_tank.2, warmer_tank.0 * WATER_C * (DHW_SET_C - 60.0), "heat from a warmer tank");

        let full_load = circuit(
            CircuitInputs {
                return_c: -20.0,
                lift_in_k: FULL_LOAD_LIFT_IN_K,
                set_c: MAXIMAL_SUPPLY_C,
                ..CircuitInputs::ordinary()
            },
            &pump,
        )
        .expect("a full-power charge");
        assert_eq!(full_load.0, FLOW_IN_KG_PER_S);
        assert_eq!(full_load.1, MAXIMAL_SUPPLY_C);
        assert_eq!(full_load.2, POWER_IN_W);
    }

    /// Python multiplies `m * c * (T_sup - T_ret)` left to right. At 0.02 kg/s and a 20 K supply rise that product
    /// is one ULP above `m * (c * 20)`: a regrouped product would give Python's other bits, which the harness
    /// compares live.
    #[test]
    fn the_hot_water_power_keeps_pythons_operation_order() {
        let stream = circuit(CircuitInputs { set_c: 70.0, ..CircuitInputs::ordinary() }, &unbounded_pump())
            .expect("a capped charge");
        let left_to_right = FLOW_IN_KG_PER_S * WATER_C * (70.0 - DHW_RETURN_C);
        let regrouped = FLOW_IN_KG_PER_S * (WATER_C * (70.0 - DHW_RETURN_C));
        assert_ne!(left_to_right, regrouped, "the two orders must give different bits");
        assert_same_bits(stream.2, left_to_right, "hot-water power");
    }

    /// `lift <= 0` decides whether the circuit runs: 0, `-0.0` and a negative lift idle it at the return with no
    /// water and no heat. A return already above the cap is never cooled: the supply stops at the return and the
    /// heat is zero. A strict `lift < 0` or a throttle that let the supply fall below the return would heat or cool
    /// water the controller never asked for.
    #[test]
    fn an_idle_circuit_and_a_hot_return_carry_no_heat() {
        let pump = unbounded_pump();
        for lift in [0.0, -0.0, -1.0] {
            let idle =
                circuit(CircuitInputs { lift_in_k: lift, ..CircuitInputs::ordinary() }, &pump).expect("no water moves");
            assert_eq!(idle, (0.0, DHW_RETURN_C, 0.0), "lift {lift}");
        }
        let hot_return =
            circuit(CircuitInputs { return_c: 80.0, ..CircuitInputs::ordinary() }, &pump).expect("a hot return");
        assert_eq!(hot_return.0, FLOW_IN_KG_PER_S);
        assert_eq!(hot_return.1, 80.0);
        assert_eq!(hot_return.2, 0.0);
        assert!(hot_return.1 >= 80.0, "the supply never falls below the return");
    }

    /// A NaN lift fails the two `< 0` and `> 100` checks and the `<= 0` idle check, so it runs the circuit and
    /// carries NaN into flow, supply and heat; `-0.0` and a negative lift idle it. A subnormal lift runs it with a
    /// tiny regulated power, a flow the pump still computes and a supply throttled to the return (zero heat); an
    /// infinite lift runs it with zero flow and a supply capped at the set temperature. A NaN guard or a strict
    /// comparison would take another branch than Python.
    #[test]
    fn non_finite_and_signed_zero_lifts_take_pythons_branch() {
        let pump = unbounded_pump();
        for lift in [f64::NAN, -0.0, 0.0, f64::from_bits(1), FULL_LOAD_LIFT_IN_K] {
            assert!(ElectricHeatingTwin::_check_delta_temperature(lift, 7).is_ok(), "lift {lift} passes the checks");
        }
        for lift in [-1.0, 100.000001, f64::INFINITY] {
            assert!(ElectricHeatingTwin::_check_delta_temperature(lift, 7).is_err(), "lift {lift} is refused");
        }
        let nan = circuit(CircuitInputs { lift_in_k: f64::NAN, ..CircuitInputs::ordinary() }, &pump)
            .expect("a NaN lift runs");
        assert!(nan.0.is_nan() && nan.1.is_nan() && nan.2.is_nan(), "a NaN lift carries NaN");
        let subnormal = f64::from_bits(1);
        let tiny = circuit(CircuitInputs { lift_in_k: subnormal, ..CircuitInputs::ordinary() }, &pump)
            .expect("a subnormal lift runs");
        let regulated = POWER_IN_W * subnormal / FULL_LOAD_LIFT_IN_K;
        assert_same_bits(tiny.0, regulated / (WATER_C * subnormal), "flow at a subnormal lift");
        assert!(tiny.0 > 0.0, "the pump still moves water");
        assert_eq!(tiny.1, DHW_RETURN_C);
        assert_eq!(tiny.2, 0.0);
        let infinite = circuit(CircuitInputs { lift_in_k: f64::INFINITY, ..CircuitInputs::ordinary() }, &pump)
            .expect("an infinite lift runs");
        assert_eq!(infinite.0, 0.0);
        assert_eq!(infinite.1, DHW_SET_C);
        assert_eq!(infinite.2, 0.0);
        // At the whole-step boundary the NaN lift reaches the outputs instead of being refused.
        let (handover, outputs) =
            outputs_of(&ordinary_value(), 7, &[("HeatingMode", 2.0), ("DeltaTemperatureNeededForDHW", f64::NAN)])
                .expect("a NaN lift is not refused");
        assert!(value_of(&handover, &outputs, "ThermalOutputDhwPower").is_nan());
        assert!(value_of(&handover, &outputs, "WaterOutputDhwMassFlowRate").is_nan());
        assert_eq!(value_of(&handover, &outputs, "ThermalOutputShPower"), 0.0);
    }

    /// A parallel step gives hot water its regulated power first and publishes the rooms' demand, the heat and its
    /// electricity one to one, the hot water's flow and supply, and both circuits' step energies `P * s / 3600`.
    /// A step that served the rooms first, forgot the step length, or published a different electricity would
    /// overdraw the connection or bill the wrong energy.
    #[test]
    fn a_parallel_step_publishes_both_circuits_heat_electricity_and_energy() {
        let (handover, outputs) = outputs_of(&ordinary_value(), 0, &[]).expect("a parallel step");
        let hot_water_power = POWER_IN_W * DHW_LIFT_IN_K / FULL_LOAD_LIFT_IN_K; // 2090 W
        let hot_water_energy = hot_water_power * STEP_SECONDS as f64 / JOULES_PER_WH; // 522.5 Wh
        assert_eq!(hot_water_energy, 522.5);
        assert_eq!(value_of(&handover, &outputs, "WaterOutputDhwMassFlowRate"), FLOW_IN_KG_PER_S);
        assert_eq!(value_of(&handover, &outputs, "WaterOutputDhwTemperature"), DHW_SET_C);
        assert_eq!(value_of(&handover, &outputs, "ThermalOutputDhwPower"), hot_water_power);
        assert_eq!(value_of(&handover, &outputs, "ThermalOutputDhwEnergy"), hot_water_energy);
        assert_eq!(value_of(&handover, &outputs, "ThermalOutputShPower"), DEMAND_IN_W);
        assert_eq!(value_of(&handover, &outputs, "ThermalOutputShEnergy"), DEMAND_IN_WH);
        for (heat, electricity) in [
            ("ThermalOutputDhwPower", "ElectricOutputDhwPower"),
            ("ThermalOutputDhwEnergy", "ElectricOutputDhwEnergy"),
            ("ThermalOutputShPower", "ElectricOutputShPower"),
            ("ThermalOutputShEnergy", "ElectricOutputShEnergy"),
        ] {
            assert_eq!(
                value_of(&handover, &outputs, heat),
                value_of(&handover, &outputs, electricity),
                "{electricity}"
            );
        }
    }

    /// In parallel mode a demand above the power the hot water leaves is clamped to `P_max - P_dhw`, and its energy
    /// to that power over the step; an infinite demand is clamped too, a demand at the available power equals it,
    /// a negative demand gets nothing and zero demand gives zero power. A step that let an infinite demand through
    /// or treated a negative one as a positive load would overdraw the appliance.
    #[test]
    fn a_demand_above_the_available_power_is_clamped_to_it() {
        let available = POWER_IN_W - POWER_IN_W * DHW_LIFT_IN_K / FULL_LOAD_LIFT_IN_K; // 6270 W
        let energy_cap = available * STEP_SECONDS as f64 / JOULES_PER_WH; // 1567.5 Wh
        assert_eq!(available, 6270.0);
        assert_eq!(energy_cap, 1567.5);
        for (demand, demand_energy, expected_power, expected_energy) in [
            (1e9, 1e9, available, energy_cap),
            (f64::INFINITY, f64::INFINITY, available, energy_cap),
            (available, 1e9, available, energy_cap),
            (DEMAND_IN_W, DEMAND_IN_WH, DEMAND_IN_W, DEMAND_IN_WH),
            (-1.0, 1e9, 0.0, 0.0),
            (0.0, 0.0, 0.0, 0.0),
        ] {
            let (handover, outputs) = outputs_of(
                &ordinary_value(),
                0,
                &[("TheoreticalHeatingDemand", demand), ("TheoreticalHeatingEnergyDemand", demand_energy)],
            )
            .expect("a parallel step");
            assert_eq!(value_of(&handover, &outputs, "ThermalOutputShPower"), expected_power, "demand {demand} W");
            assert_eq!(value_of(&handover, &outputs, "ThermalOutputShEnergy"), expected_energy, "demand {demand} W");
        }
    }

    /// Python's `min` keeps the first argument on a tie and does no NaN handling: a NaN demand is carried into the
    /// rooms' power (not refused), `-0.0` keeps its sign because `-0.0 < 0` fails, and a subnormal demand passes
    /// through. A NaN guard, a `<= 0` check or a saturated infinity would take another branch than Python.
    #[test]
    fn non_finite_and_signed_zero_demands_take_pythons_min_branch() {
        let nan = outputs_of(&ordinary_value(), 0, &[("TheoreticalHeatingDemand", f64::NAN)])
            .expect("a NaN demand is not refused");
        assert!(value_of(&nan.0, &nan.1, "ThermalOutputShPower").is_nan());
        assert_eq!(value_of(&nan.0, &nan.1, "ThermalOutputShEnergy"), DEMAND_IN_WH);
        let signed_zero = outputs_of(
            &ordinary_value(),
            0,
            &[("TheoreticalHeatingDemand", -0.0), ("TheoreticalHeatingEnergyDemand", 0.0)],
        )
        .expect("a signed zero demand is not negative");
        assert_same_bits(value_of(&signed_zero.0, &signed_zero.1, "ThermalOutputShPower"), -0.0, "power at -0.0 W");
        let subnormal = f64::from_bits(1);
        assert!(subnormal > 0.0 && subnormal < f64::MIN_POSITIVE, "the test needs a subnormal demand");
        let tiny = outputs_of(&ordinary_value(), 0, &[("TheoreticalHeatingDemand", subnormal)])
            .expect("a subnormal demand is not negative");
        assert_same_bits(value_of(&tiny.0, &tiny.1, "ThermalOutputShPower"), subnormal, "power at a subnormal demand");
    }

    /// Each mode publishes its own heat: off gives nothing and idles the hot-water supply at the tank's return;
    /// space heating delivers the building's stated power and energy with no hot water; hot water alone delivers
    /// only the charge. A heater without a tank idles that circuit at Python's 0 °C. A mode that also ran the other
    /// circuit, or read a return from a tank it does not have, would bill heat the controller never asked for.
    #[test]
    fn each_mode_publishes_only_the_circuits_it_runs() {
        for (mode, space_power, space_energy, dhw_power, dhw_supply) in [
            (0.0, 0.0, 0.0, 0.0, DHW_RETURN_C),
            (1.0, DEMAND_IN_W, DEMAND_IN_WH, 0.0, DHW_RETURN_C),
            (2.0, 0.0, 0.0, POWER_IN_W * DHW_LIFT_IN_K / FULL_LOAD_LIFT_IN_K, DHW_SET_C),
        ] {
            let (handover, outputs) = outputs_of(&ordinary_value(), 0, &[("HeatingMode", mode)]).expect("a step");
            assert_eq!(value_of(&handover, &outputs, "ThermalOutputShPower"), space_power, "mode {mode}");
            assert_eq!(value_of(&handover, &outputs, "ThermalOutputShEnergy"), space_energy, "mode {mode}");
            assert_eq!(value_of(&handover, &outputs, "ThermalOutputDhwPower"), dhw_power, "mode {mode}");
            assert_eq!(value_of(&handover, &outputs, "WaterOutputDhwTemperature"), dhw_supply, "mode {mode}");
            assert_eq!(value_of(&handover, &outputs, "ElectricOutputShPower"), space_power, "mode {mode}");
            assert_eq!(value_of(&handover, &outputs, "ElectricOutputDhwPower"), dhw_power, "mode {mode}");
        }
        let without = configured_value(false, POWER_IN_W, STEP_SECONDS, MAXIMAL_SUPPLY_C);
        let (handover, outputs) =
            outputs_of(&without, 0, &[("HeatingMode", 1.0)]).expect("space heating without a tank");
        let no_tank_return = 0.0; // source: hisim/components/dual_circuit_system.py, DualCircuitHotWater.RETURN_TEMPERATURE_WITHOUT_TANK_IN_CELSIUS
        assert_eq!(value_of(&handover, &outputs, "WaterOutputDhwTemperature"), no_tank_return);
        assert_eq!(value_of(&handover, &outputs, "ThermalOutputShPower"), DEMAND_IN_W);
    }

    /// Python writes a step's energy as `power * seconds / 3600`: at 100 W and a 60 s step that is 100 / 60 Wh,
    /// one ULP above `power / 3600 * seconds`. A step that divided first would give Python's other bits, which the
    /// harness compares live; at 3600 s the energy is the power itself, 100 Wh.
    #[test]
    fn the_step_energy_keeps_pythons_operation_order() {
        let parsed = handover(&configured_value(true, POWER_IN_W, 60, MAXIMAL_SUPPLY_C));
        let twin = ElectricHeatingTwin::from_handover(&parsed).expect("builds");
        let mut outputs = Outputs::new(parsed.output_names.len());
        twin.publish_heat(
            &mut outputs,
            &SpaceHeatingDelivery { power_in_watt: 100.0, energy_in_watt_hour: 100.0 },
            (0.0, DHW_RETURN_C, 100.0),
        );
        let energy = 100.0 * 60.0 / JOULES_PER_WH;
        let divide_first = 100.0 / JOULES_PER_WH * 60.0;
        assert_ne!(energy, divide_first, "the two orders must give different bits");
        assert_same_bits(value_of(&parsed, outputs.values(), "ThermalOutputDhwEnergy"), energy, "hot-water energy");
        assert_eq!(value_of(&parsed, outputs.values(), "ElectricOutputDhwEnergy"), energy);
        assert_eq!(value_of(&parsed, outputs.values(), "ThermalOutputDhwPower"), 100.0);
        let hour = handover(&configured_value(true, POWER_IN_W, 3600, MAXIMAL_SUPPLY_C));
        let hour_twin = ElectricHeatingTwin::from_handover(&hour).expect("builds");
        let mut hour_outputs = Outputs::new(hour.output_names.len());
        hour_twin.publish_heat(
            &mut hour_outputs,
            &SpaceHeatingDelivery { power_in_watt: 100.0, energy_in_watt_hour: 100.0 },
            (0.0, DHW_RETURN_C, 100.0),
        );
        assert_eq!(value_of(&hour, hour_outputs.values(), "ThermalOutputDhwEnergy"), 100.0);
    }

    /// The heater keeps no state: two identical steps publish identical outputs, a value handed to `set_state` is
    /// ignored, and save/restore leave the debug snapshot empty. A step that started reading a saved state would
    /// make a repeated pass depend on the pass before it.
    #[test]
    fn two_identical_steps_publish_identical_outputs() {
        let parsed = handover(&ordinary_value());
        let mut twin = ElectricHeatingTwin::from_handover(&parsed).expect("builds");
        let inputs = inputs_of(&parsed, &[]);
        let mut first = Outputs::new(parsed.output_names.len());
        twin.simulate(Step { timestep: 0, force_convergence: false }, &inputs, &mut first).expect("a step");
        twin.save_state();
        twin.restore_state();
        twin.set_state("state.some_path", &StateValue::Float(1.0)).expect("no state to set");
        let mut second = Outputs::new(parsed.output_names.len());
        twin.simulate(Step { timestep: 1, force_convergence: false }, &inputs, &mut second).expect("a step");
        assert_eq!(first.values(), second.values());
        assert!(twin.get_state().is_empty());
    }

    /// An unknown controller mode would otherwise silently pick a heating branch: Python's enum refuses it with a
    /// `ValueError` whose message names the value as Python's `repr` spells it. A swallowed refusal or a renamed
    /// class would hide a broken controller from its caller.
    #[test]
    fn unknown_modes_are_refused_with_pythons_class_and_message() {
        const NOT_A_MODE: &str = "is not a valid HeatingMode"; // source: Python's enum.Enum __new__, values spelled by hisim_component::numbers::py_float_repr
        for mode in [4.0, 2.5, -1.0, f64::NAN, f64::INFINITY, f64::NEG_INFINITY, 1e300, f64::from_bits(1)] {
            let refusal = refusal_of(&ordinary_value(), 7, &[("HeatingMode", mode)]);
            assert_refusal(refusal, "ValueError", &format!("{} {NOT_A_MODE}", py_float_repr(mode)));
        }
    }

    /// Python's two lift checks are `< 0` and `> 100`: negative and implausible lifts are refused with their two
    /// messages, the latter naming the timestep; exactly 100 K passes and a NaN fails both comparisons. A
    /// `<=`/`>=` rewrite or a NaN-free comparison would refuse a plausible lift or let a broken controller's through.
    #[test]
    fn lift_refusals_keep_pythons_class_and_message() {
        const NEGATIVE: &str = "Delta temperature is {} °Cbut it should not be negative because electric heating cannot provide cooling. Please check your electric heating controller."; // source: hisim/components/generic_electric_heating.py, ElectricHeating._check_delta_temperature
        const TOO_HIGH: &str = "Delta temperature is {} °C in timestep 7.This is way too high. "; // source: hisim/components/generic_electric_heating.py, ElectricHeating._check_delta_temperature
        assert_refusal(
            refusal_of(&ordinary_value(), 7, &[("HeatingMode", 2.0), ("DeltaTemperatureNeededForDHW", -1e-9)]),
            "ValueError",
            &NEGATIVE.replace("{}", "-1e-09"),
        );
        for (lift, spelling) in [(100.000001, "100.000001"), (f64::INFINITY, "inf")] {
            assert_refusal(
                refusal_of(&ordinary_value(), 7, &[("HeatingMode", 2.0), ("DeltaTemperatureNeededForDHW", lift)]),
                "ValueError",
                &TOO_HIGH.replace("{}", spelling),
            );
        }
        assert!(ElectricHeatingTwin::_check_delta_temperature(FULL_LOAD_LIFT_IN_K, 7).is_ok());
        assert!(ElectricHeatingTwin::_check_delta_temperature(f64::NAN, 7).is_ok());
    }

    /// A set temperature above the heater's maximal supply would make a charge never end; a charge that takes the
    /// whole maximal power leaves nothing for the rooms, and a heater with no power leaves nothing either. Each is
    /// refused with Python's class and the whole message a caller reads, built here from round inputs and the law
    /// `m c (T_sup - T_ret)`; a swallowed refusal would publish a charge or a demand that overdraws the appliance.
    #[test]
    fn supply_cap_and_power_refusals_keep_pythons_class_and_message() {
        const ABOVE_MAXIMUM: &str = "The hot-water set temperature 80.5 °C lies above the generator's maximum supply temperature 80.0 °C, so a charge towards it never ends; lower the controller's set temperature or raise the generator's maximum."; // source: hisim/hydronics.py, capped_hot_water_supply_temperature_c
        const WHOLE_POWER: &str = "Electric load for DHW {}W is equal or higher than maximal electric load {}. "; // source: hisim/components/generic_electric_heating.py, ElectricHeating.space_heating_delivery
        assert_refusal(
            refusal_of(&ordinary_value(), 7, &[("HeatingMode", 2.0), ("SupplyTemperatureSetForDHWInCelsius", 80.5)]),
            "SetTemperatureAboveMaximumError",
            ABOVE_MAXIMUM,
        );
        // At 100 K from -20 °C the full-power charge supplies 80 °C: 0.02 kg/s carries 8360 W, all the power there is.
        let whole = refusal_of(
            &ordinary_value(),
            7,
            &[
                ("HeatingMode", 3.0),
                ("DeltaTemperatureNeededForDHW", FULL_LOAD_LIFT_IN_K),
                ("WaterInputTemperatureDhw", -20.0),
                ("SupplyTemperatureSetForDHWInCelsius", MAXIMAL_SUPPLY_C),
                ("TheoreticalHeatingDemand", 1000.0),
            ],
        );
        let hot_water_power = FLOW_IN_KG_PER_S * WATER_C * (MAXIMAL_SUPPLY_C - (-20.0));
        assert_eq!(hot_water_power, POWER_IN_W);
        let message = WHOLE_POWER.replacen("{}", &py_float_repr(hot_water_power), 1).replacen(
            "{}",
            &py_float_repr(POWER_IN_W),
            1,
        );
        assert_refusal(whole, "ValueError", &message);
        let no_power = configured_value(true, 0.0, STEP_SECONDS, MAXIMAL_SUPPLY_C);
        assert_refusal(
            refusal_of(&no_power, 7, &[("HeatingMode", 3.0), ("TheoreticalHeatingDemand", 1000.0)]),
            "ValueError",
            "Electric load for DHW 0.0W is equal or higher than maximal electric load 0.0. ",
        );
    }

    /// A hot-water mode on a heater without DHW inputs reaches Python's missing attribute, but only after the lift
    /// check: a negative lift is refused first. A twin that bound a set-temperature input it does not declare, or
    /// checked the attribute before the lift, would hide a broken controller or a missing tank input from its caller.
    #[test]
    fn a_hot_water_mode_without_preparation_is_an_attribute_error() {
        const ATTRIBUTE: &str =
            "'ElectricHeating' object has no attribute 'supply_temperature_set_for_dhw_in_celsius_channel'"; // source: hisim/components/generic_electric_heating.py, ElectricHeating.hot_water_circuit_of_step
        let value = configured_value(false, POWER_IN_W, STEP_SECONDS, MAXIMAL_SUPPLY_C);
        for mode in [2.0, 3.0] {
            assert_refusal(refusal_of(&value, 7, &[("HeatingMode", mode)]), "AttributeError", ATTRIBUTE);
        }
        let negative = refusal_of(&value, 7, &[("HeatingMode", 2.0), ("DeltaTemperatureNeededForDHW", -1.0)]);
        assert_eq!(negative.class_name, "ValueError");
        assert!(negative.message.contains("should not be negative"), "{negative}");
    }

    /// A negative maximal power regulates a negative heat, so the pump's flow is negative and Python's hydronics
    /// refuses it before any output is published. The refused flow is `-1000 / (4180 * 25)` kg/s, worked out here
    /// from the round inputs; a twin that clamped the flow to zero would hide a broken configuration.
    #[test]
    fn a_negative_mass_flow_is_refused_by_hydronics() {
        const NEGATIVE_FLOW: &str = "mass_flow_kg_per_s must be >= 0 kg/s, got {}."; // source: hisim/hydronics.py, circuit_power_w
        let value = configured_value(true, -1000.0, STEP_SECONDS, MAXIMAL_SUPPLY_C);
        let refusal = refusal_of(&value, 7, &[("HeatingMode", 2.0)]);
        let flow = -1000.0 / (WATER_C * DHW_LIFT_IN_K);
        assert!(flow < 0.0, "the test needs a negative flow");
        assert_refusal(refusal, "NegativeMassFlowError", &NEGATIVE_FLOW.replace("{}", &py_float_repr(flow)));
    }
}
