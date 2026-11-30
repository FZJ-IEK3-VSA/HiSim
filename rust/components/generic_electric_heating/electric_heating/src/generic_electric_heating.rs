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
    use super::*;
    use serde_json::{json, Value};

    /// A recorded whole hand-over of this component, with hot-water preparation and a 900 s step.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// One recorded operating point of `ElectricHeating.hot_water_circuit`, computed with the Python class.
    #[derive(Debug, Clone, Copy)]
    struct CircuitCase {
        /// `return_temperature_in_celsius`, in °C.
        return_temperature_in_celsius: f64,
        /// `lift_in_kelvin`, in K.
        lift_in_kelvin: f64,
        /// `supply_temperature_set_in_celsius`, in °C.
        supply_temperature_set_in_celsius: f64,
        /// `maximal_supply_temperature_in_celsius`, in °C.
        maximal_supply_temperature_in_celsius: f64,
        /// `maximal_power_in_watt`, in W.
        maximal_power_in_watt: f64,
        /// Python's `(mass_flow_kg_per_s, t_supply_c, power_w)`.
        expected: FluidStream,
    }

    /// Build a hand-over of the example's shape for one realized configuration and run step length.
    ///
    /// The example's top-level step length stays 900 s: a whole component reads the run's parameters instead.
    fn handover_value(
        with_hot_water: bool,
        maximum_power_in_watt: f64,
        seconds_per_timestep: i64,
        maximal_supply_in_celsius: f64,
    ) -> Value {
        let mut value: Value = serde_json::from_str(EXAMPLE).expect("the example parses");
        value["config"]["with_domestic_hot_water_preparation"] = json!(with_hot_water);
        value["config"]["maximum_electric_power_w"] = json!(maximum_power_in_watt);
        value["config"]["maximal_dhw_supply_temperature_in_celsius"] = json!(maximal_supply_in_celsius);
        value["simulation_parameters"]["seconds_per_timestep"] = json!(seconds_per_timestep);
        if !with_hot_water {
            let common = value["input_names"].as_array().expect("input names")[..4].to_vec();
            value["input_names"] = json!(common);
            value["connected_inputs"] = json!([true, true, true, true]);
        }
        value
    }

    /// Parse one hand-over value into the shared reader's strict record.
    fn handover(value: &Value) -> Handover {
        Handover::parse(&value.to_string()).expect("a hand-over")
    }

    /// Build the whole component from one hand-over value.
    fn built_twin(value: &Value) -> (Handover, ElectricHeatingTwin) {
        let handover = handover(value);
        let twin = ElectricHeatingTwin::from_handover(&handover).expect("builds");
        (handover, twin)
    }

    /// Inputs by field name, in the hand-over's order; a later entry overrides an earlier one of the same name.
    fn input_values(handover: &Handover, values: &[(&str, f64)]) -> Vec<f64> {
        let mut inputs = vec![0.0; handover.input_names.len()];
        for &(name, value) in values {
            if let Some(index) = handover.input_names.iter().position(|candidate| candidate.as_str() == name) {
                inputs[index] = value;
            }
        }
        inputs
    }

    /// One call of the component's step, with its outputs in the hand-over's order.
    fn call(
        twin: &mut ElectricHeatingTwin,
        handover: &Handover,
        step: Step,
        values: &[(&str, f64)],
    ) -> Result<Vec<Option<f64>>, Refusal> {
        let inputs = input_values(handover, values);
        let mut outputs = Outputs::new(handover.output_names.len());
        twin.simulate(step, &inputs, &mut outputs)?;
        Ok(outputs.values().to_vec())
    }

    /// An ordinary step's inputs; tests append the one or two values they vary.
    fn base_inputs(mode: f64) -> Vec<(&'static str, f64)> {
        vec![
            ("HeatingMode", mode),
            ("DeltaTemperatureNeededForDHW", 25.0),
            ("TheoreticalHeatingDemand", 2000.0),
            ("TheoreticalHeatingEnergyDemand", 450.0),
            ("SupplyTemperatureSetForDHWInCelsius", 75.0),
            ("WaterInputTemperatureDhw", 50.0),
            ("WaterInputMassFlowRateReturningDhw", 0.0),
        ]
    }

    /// A refusal must carry Python's exception class and its whole message.
    fn assert_refusal(result: Result<Vec<Option<f64>>, Refusal>, class_name: &str, message: &str) {
        let refusal = result.expect_err("a refusal");
        assert_eq!(refusal.class_name, class_name, "{refusal}");
        assert_eq!(refusal.message, message, "{refusal}");
    }

    /// The constructor derives the configuration, parameters and pump that Python's stand-in builds.
    #[test]
    fn the_constructor_derives_pythons_values_and_keeps_no_state() {
        let value = handover_value(true, 8123.4, 60, 65.0);
        let (handover, mut twin) = built_twin(&value);
        assert_eq!(handover.parameters().expect("parameters").seconds_per_timestep, 60);
        assert_eq!(handover.seconds_per_timestep, 900);
        assert_eq!(twin.seconds_per_timestep, 60);
        assert_eq!(twin.config.maximum_electric_power_w, 8123.4);
        assert_eq!(twin.config.maximal_dhw_supply_temperature_in_celsius, 65.0);
        assert!(twin.config.with_domestic_hot_water_preparation);
        assert_eq!(twin.hot_water_pump.minimal_mass_flow_in_kg_per_second, 0.0);
        assert!(twin.hot_water_pump.maximal_mass_flow_in_kg_per_second.is_infinite());
        assert!(twin.ports.hot_water_inputs.is_some());
        assert!(twin.get_state().is_empty());
        twin.set_state("any.path", &StateValue::Float(1.0)).expect("ignores the given value");
        twin.save_state();
        twin.restore_state();
        assert!(twin.get_state().is_empty());
    }

    /// A whole component needs the run's simulation parameters, not a hand-over of a twin of the step.
    #[test]
    fn a_handover_without_simulation_parameters_is_refused() {
        let mut value = handover_value(true, 8123.4, 900, 80.0);
        value.as_object_mut().expect("a hand-over object").remove("simulation_parameters");
        let refusal = ElectricHeatingTwin::from_handover(&handover(&value)).expect_err("no parameters");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("simulation_parameters"), "{refusal}");
    }

    /// A forced pass returns before the mode is read, so it publishes nothing even with an invalid mode.
    #[test]
    fn a_forced_pass_publishes_nothing() {
        let value = handover_value(true, 8123.4, 900, 80.0);
        let (handover, mut twin) = built_twin(&value);
        let outputs = call(&mut twin, &handover, Step { timestep: 0, force_convergence: true }, &base_inputs(4.0))
            .expect("the pass returns before the mode");
        assert!(outputs.iter().all(Option::is_none));
    }

    /// Recorded from Python's `min(P_max * lift / 100, P_max)`, including its cap and a negative power.
    #[test]
    fn the_regulated_power_matches_python() {
        for (power, lift, expected) in [
            (6000.0, 25.0, 1500.0),
            (7780.752200000001, 25.0, 1945.1880500000002),
            (7780.752200000001, 99.999999, 7780.75212219248),
            (8123.4, 150.0, 8123.4),
            (-1000.0, 25.0, -1000.0),
        ] {
            assert_eq!(ElectricHeatingTwin::regulated_power_in_watt(power, lift), expected, "{power} W, {lift} K");
        }
        assert!(ElectricHeatingTwin::regulated_power_in_watt(6000.0, f64::NAN).is_nan());
    }

    /// Recorded from `ElectricHeating.hot_water_circuit`: an uncapped charge, a capped charge, a tank's step mean
    /// and a full-power charge, plus the idle circuit of a lift of zero.
    #[test]
    fn the_hot_water_circuit_matches_python_at_recorded_operating_points() {
        let pump = ControllerLiftPump::new().expect("the default bounds are valid");
        let cases = [
            CircuitCase {
                return_temperature_in_celsius: 50.0,
                lift_in_kelvin: 25.0,
                supply_temperature_set_in_celsius: 75.0,
                maximal_supply_temperature_in_celsius: 80.0,
                maximal_power_in_watt: 6000.0,
                expected: (0.014354066985645933, 75.0, 1500.0),
            },
            CircuitCase {
                return_temperature_in_celsius: 50.0,
                lift_in_kelvin: 25.0,
                supply_temperature_set_in_celsius: 70.0,
                maximal_supply_temperature_in_celsius: 80.0,
                maximal_power_in_watt: 6000.0,
                expected: (0.014354066985645933, 70.0, 1200.0),
            },
            CircuitCase {
                return_temperature_in_celsius: 50.811114569185534,
                lift_in_kelvin: 25.0,
                supply_temperature_set_in_celsius: 75.0,
                maximal_supply_temperature_in_celsius: 80.0,
                maximal_power_in_watt: 7780.752200000001,
                expected: (0.018614239712918663, 75.0, 1882.0772353135762),
            },
            CircuitCase {
                return_temperature_in_celsius: -20.0,
                lift_in_kelvin: 100.0,
                supply_temperature_set_in_celsius: 80.0,
                maximal_supply_temperature_in_celsius: 80.0,
                maximal_power_in_watt: 8123.4,
                expected: (0.01943397129186603, 80.0, 8123.400000000001),
            },
        ];
        for case in cases {
            let stream = ElectricHeatingTwin::hot_water_circuit(&HotWaterCircuitRequest {
                return_temperature_in_celsius: case.return_temperature_in_celsius,
                lift_in_kelvin: case.lift_in_kelvin,
                supply_temperature_set_in_celsius: case.supply_temperature_set_in_celsius,
                maximal_supply_temperature_in_celsius: case.maximal_supply_temperature_in_celsius,
                maximal_power_in_watt: case.maximal_power_in_watt,
                pump: &pump,
            })
            .expect("a positive flow");
            assert_eq!(stream, case.expected, "{case:?}");
        }
        let idle = ElectricHeatingTwin::hot_water_circuit(&HotWaterCircuitRequest {
            return_temperature_in_celsius: 50.0,
            lift_in_kelvin: 0.0,
            supply_temperature_set_in_celsius: 75.0,
            maximal_supply_temperature_in_celsius: 80.0,
            maximal_power_in_watt: 6000.0,
            pump: &pump,
        })
        .expect("no water moves");
        assert_eq!(idle, (0.0, 50.0, 0.0));
    }

    /// Every mode Python's enum refuses gives its exact `ValueError` message.
    #[test]
    fn unknown_modes_are_refused_with_pythons_messages() {
        let value = handover_value(true, 8123.4, 900, 80.0);
        let (handover, mut twin) = built_twin(&value);
        for (mode, message) in [
            (4.0, "4.0 is not a valid HeatingMode"),
            (2.5, "2.5 is not a valid HeatingMode"),
            (-1.0, "-1.0 is not a valid HeatingMode"),
            (f64::NAN, "nan is not a valid HeatingMode"),
            (f64::INFINITY, "inf is not a valid HeatingMode"),
            (1e300, "1e+300 is not a valid HeatingMode"),
        ] {
            let values = base_inputs(mode);
            assert_refusal(
                call(&mut twin, &handover, Step { timestep: 7, force_convergence: false }, &values),
                "ValueError",
                message,
            );
        }
    }

    /// Negative and implausible lifts are refused with Python's two messages, the latter naming the timestep.
    #[test]
    fn lift_refusals_match_pythons_messages() {
        let value = handover_value(true, 8123.4, 900, 80.0);
        let (handover, mut twin) = built_twin(&value);
        let mut negative = base_inputs(2.0);
        negative.push(("DeltaTemperatureNeededForDHW", -1e-9));
        assert_refusal(
            call(&mut twin, &handover, Step { timestep: 7, force_convergence: false }, &negative),
            "ValueError",
            "Delta temperature is -1e-09 °Cbut it should not be negative because electric heating cannot provide cooling. Please check your electric heating controller.",
        );
        let mut high = base_inputs(2.0);
        high.push(("DeltaTemperatureNeededForDHW", 100.000001));
        assert_refusal(
            call(&mut twin, &handover, Step { timestep: 7, force_convergence: false }, &high),
            "ValueError",
            "Delta temperature is 100.000001 °C in timestep 7.This is way too high. ",
        );
    }

    /// The hydronic cap, a full-power charge and a heater with no power all refuse as Python does.
    #[test]
    fn supply_cap_and_power_refusals_match_pythons_messages() {
        let value = handover_value(true, 8123.4, 900, 80.0);
        let (handover, mut twin) = built_twin(&value);
        let mut set_above_maximum = base_inputs(2.0);
        set_above_maximum.push(("SupplyTemperatureSetForDHWInCelsius", 80.5));
        assert_refusal(
            call(&mut twin, &handover, Step { timestep: 7, force_convergence: false }, &set_above_maximum),
            "SetTemperatureAboveMaximumError",
            "The hot-water set temperature 80.5 °C lies above the generator's maximum supply temperature 80.0 °C, so a charge towards it never ends; lower the controller's set temperature or raise the generator's maximum.",
        );
        let mut whole_power = base_inputs(3.0);
        whole_power.push(("DeltaTemperatureNeededForDHW", 100.0));
        whole_power.push(("WaterInputTemperatureDhw", -20.0));
        whole_power.push(("SupplyTemperatureSetForDHWInCelsius", 80.0));
        whole_power.push(("TheoreticalHeatingDemand", 1000.0));
        assert_refusal(
            call(&mut twin, &handover, Step { timestep: 7, force_convergence: false }, &whole_power),
            "ValueError",
            "Electric load for DHW 8123.400000000001W is equal or higher than maximal electric load 8123.4. ",
        );
        let no_power_value = handover_value(true, 0.0, 900, 80.0);
        let (no_power_handover, mut no_power_twin) = built_twin(&no_power_value);
        let mut no_power = base_inputs(3.0);
        no_power.push(("DeltaTemperatureNeededForDHW", 20.0));
        no_power.push(("TheoreticalHeatingDemand", 1000.0));
        assert_refusal(
            call(&mut no_power_twin, &no_power_handover, Step { timestep: 7, force_convergence: false }, &no_power),
            "ValueError",
            "Electric load for DHW 0.0W is equal or higher than maximal electric load 0.0. ",
        );
    }

    /// A hot-water mode on a heater without DHW inputs reaches Python's missing attribute after the lift check.
    #[test]
    fn a_hot_water_mode_without_preparation_is_an_attribute_error() {
        let value = handover_value(false, 6000.0, 900, 80.0);
        let (handover, mut twin) = built_twin(&value);
        let values = base_inputs(2.0);
        assert_refusal(
            call(&mut twin, &handover, Step { timestep: 7, force_convergence: false }, &values),
            "AttributeError",
            "'ElectricHeating' object has no attribute 'supply_temperature_set_for_dhw_in_celsius_channel'",
        );
    }

    /// A negative maximal power makes the pump's flow negative and the shared hydronics circuit refuses it.
    #[test]
    fn a_negative_mass_flow_is_refused_by_hydronics() {
        let value = handover_value(true, -1000.0, 900, 80.0);
        let (handover, mut twin) = built_twin(&value);
        let values = base_inputs(2.0);
        assert_refusal(
            call(&mut twin, &handover, Step { timestep: 7, force_convergence: false }, &values),
            "NegativeMassFlowError",
            "mass_flow_kg_per_s must be >= 0 kg/s, got -0.009569377990430622.",
        );
    }
}
