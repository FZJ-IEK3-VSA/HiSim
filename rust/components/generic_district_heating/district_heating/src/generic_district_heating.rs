//! `hisim/components/generic_district_heating.py`'s whole `DistrictHeating` component in plain Rust: the substation
//! that takes heat from a district heating network for space heating and, optionally, domestic hot water.
//!
//! [`DistrictHeatingTwin`] mirrors `__init__`, `i_prepare_simulation` (Python's `pass`), `i_simulate`,
//! `i_save_state` and `i_restore_state`. [`DistrictHeatingConstruction::from_config`] derives what `__init__` does
//! from the realized [`DistrictHeatingConfig`] and the run's parameters: it builds the hot-water circuit's
//! [`FixedLiftPump`] over the 100 K design lift, refuses a configuration that asks the substation to pump its
//! space-heating loop, and holds the connected load and the step length. The ports are bound by name from the
//! hand-over; the three hot-water inputs exist only with hot-water preparation. Python's internals are not read.
//!
//! In a step the controller's [`HeatingMode`] decides which circuits run. A hot-water mode pumps the connected load
//! over the design lift, throttles the supply at the controller's set temperature and books the heat the water
//! carries; the space-heating circuit lifts the distribution system's flow, limited by the connected load the hot
//! water leaves. [`publish_circuits`] publishes both circuits and the heat drawn from the network. Every expression
//! keeps Python's order of operations, and the idle streams, the carrying stream, the throttle and water's constants
//! come from `hisim-hydronics`.

use hisim_component::numbers::py_float_repr;
use hisim_component::{Component, Fields, Handover, Outputs, Refusal, SimulationParameters, StateValue, Step};
use hisim_hydronics::engine::{
    fluid_stream_carrying, fluid_stream_idle, throttled_supply_temperature_c, FluidStream, JOULES_PER_WATT_HOUR,
    WATER_SPECIFIC_HEAT_J_PER_KG_K,
};

use crate::dual_circuit_system::{DualCircuitHotWater, HeatingMode, CHARGING_MODES};
use crate::ports::{DistrictHeatingInputs, DistrictHeatingOutputs, HotWaterInputs};
use crate::pumps::FixedLiftPump;
use crate::py_div;

/// `DistrictHeating.DHW_PUMP_DESIGN_LIFT_IN_KELVIN`: the lift the hot-water pump's flow carries the connected load
/// over, in K: `m = P_connected / (c * 100 K)`.
pub const DHW_PUMP_DESIGN_LIFT_IN_KELVIN: f64 = 100.0;

/// `DistrictHeating.MAXIMAL_PLAUSIBLE_LIFT_IN_KELVIN`: the largest lift the controller may ask for, in K.
pub const MAXIMAL_PLAUSIBLE_LIFT_IN_KELVIN: f64 = 100.0;

/// `FixedLiftPump`'s default smallest flow, in kg/s: no smallest flow.
const NO_SMALLEST_MASS_FLOW_IN_KG_PER_SECOND: f64 = 0.0;

/// `FixedLiftPump`'s default largest flow, in kg/s: `math.inf`, no largest flow.
const NO_LARGEST_MASS_FLOW_IN_KG_PER_SECOND: f64 = f64::INFINITY;

/// `DistrictHeatingConfig`: the realized fields of the configuration class, read as the types it declares.
///
/// Python's reader has decoded and validated the identity, resolved every sized field and checked the simulation
/// window before the hand-over is written; the component reads no identity and no unresolved size here. A `null` in
/// a float field is strict JSON's spelling of a NaN. The five optional cost fields are declared by the configuration
/// and read with it, although the step never uses them (the reports stay Python's).
#[derive(Debug, Clone, PartialEq)]
pub struct DistrictHeatingConfig {
    /// `with_domestic_hot_water_preparation`: whether the substation also prepares domestic hot water.
    pub with_domestic_hot_water_preparation: bool,
    /// `pumps_space_heating_loop`: whether the substation would pump its space-heating loop; only `false` is built.
    pub pumps_space_heating_loop: bool,
    /// `device_co2_footprint_in_kg`: the investment's CO2 footprint, in kg, or `None`.
    pub device_co2_footprint_in_kg: Option<f64>,
    /// `investment_costs_in_euro`: the investment cost, in euro, or `None`.
    pub investment_costs_in_euro: Option<f64>,
    /// `lifetime_in_years`: the device's lifetime, in years, or `None`.
    pub lifetime_in_years: Option<f64>,
    /// `maintenance_costs_in_euro_per_year`: the maintenance cost, in euro per year, or `None`.
    pub maintenance_costs_in_euro_per_year: Option<f64>,
    /// `subsidy_as_percentage_of_investment_costs`: the subsidy, in percent, or `None`.
    pub subsidy_as_percentage_of_investment_costs: Option<f64>,
    /// `connected_load_in_w`: the resolved contracted connected load, in W.
    pub connected_load_in_w: f64,
}

impl DistrictHeatingConfig {
    /// Read the realized configuration in the dataclass's field order, each field as the type it declares.
    ///
    /// # Errors
    /// A `ValueError` refusal for a missing or mistyped field.
    pub fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        Ok(Self {
            with_domestic_hot_water_preparation: fields.bool("with_domestic_hot_water_preparation")?,
            pumps_space_heating_loop: fields.bool("pumps_space_heating_loop")?,
            device_co2_footprint_in_kg: fields.optional_f64("device_co2_footprint_in_kg")?,
            investment_costs_in_euro: fields.optional_f64("investment_costs_in_euro")?,
            lifetime_in_years: fields.optional_f64("lifetime_in_years")?,
            maintenance_costs_in_euro_per_year: fields.optional_f64("maintenance_costs_in_euro_per_year")?,
            subsidy_as_percentage_of_investment_costs: fields
                .optional_f64("subsidy_as_percentage_of_investment_costs")?,
            connected_load_in_w: fields.f64_or_nan("connected_load_in_w")?,
        })
    }
}

/// `SpaceHeatingCircuit`: the substation's space-heating circuit in one step.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SpaceHeatingCircuit {
    /// `thermal_power_in_watt`: the heat the circuit delivers, in W.
    pub thermal_power_in_watt: f64,
    /// `thermal_energy_in_watt_hour`: the heat of the step, in Wh.
    pub thermal_energy_in_watt_hour: f64,
    /// `supply_temperature_in_celsius`: the circuit's supply temperature, in °C.
    pub supply_temperature_in_celsius: f64,
    /// `mass_flow_in_kg_per_second`: the distribution system's flow, in kg/s.
    pub mass_flow_in_kg_per_second: f64,
}

impl SpaceHeatingCircuit {
    /// `SpaceHeatingCircuit.idle`: no heat, no flow, the supply at the circuit's return, in °C.
    pub fn idle(supply_temperature_in_celsius: f64) -> Self {
        Self {
            thermal_power_in_watt: 0.0,
            thermal_energy_in_watt_hour: 0.0,
            supply_temperature_in_celsius,
            mass_flow_in_kg_per_second: 0.0,
        }
    }
}

/// The keyword-only arguments of `DistrictHeating.hot_water_circuit`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct HotWaterCircuitRequest {
    /// The circuit's return temperature, the tank's step mean, in °C.
    pub return_temperature_in_celsius: f64,
    /// The lift the controller asks for, in K; 0 or less asks for no hot water.
    pub lift_in_kelvin: f64,
    /// The supply temperature the controller aims at, in °C.
    pub supply_temperature_set_in_celsius: f64,
    /// The substation's connected load, in W.
    pub connected_load_in_watt: f64,
    /// The substation's hot-water pump.
    pub pump: FixedLiftPump,
}

/// The four positional arguments of `DistrictHeating._calculate_space_heating_outputs`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SpaceHeatingRequest {
    /// The distribution system's flow, in kg/s.
    pub water_mass_flow_rate_in_kg_per_s: f64,
    /// The lift the controller asks for, in K.
    pub delta_temperature_needed_in_celsius: f64,
    /// The distribution water's temperature, in °C.
    pub water_input_temperature_deg_c: f64,
    /// `available_load_in_w`: the connected load the hot water leaves, in W.
    pub available_load_in_w: f64,
}

/// `DistrictHeating.hot_water_circuit`: one step's hot-water flow, supply and heat, in kg/s, °C and W.
///
/// With no request (`lift <= 0`) the circuit moves no water at its return. Otherwise the pump runs at the connected
/// load over its design lift, the supply is throttled at the controller's set temperature and never below the
/// return, and the heat is what that water carries.
///
/// # Errors
/// A `ZeroDivisionError` or `NegativeMassFlowError` refusal where Python's arithmetic or `FluidStream.carrying`
/// raises one.
pub fn hot_water_circuit(request: &HotWaterCircuitRequest) -> Result<FluidStream, Refusal> {
    if request.lift_in_kelvin <= 0.0 {
        return Ok(fluid_stream_idle(request.return_temperature_in_celsius));
    }
    let pumped = request.pump.operating_point(request.connected_load_in_watt, request.return_temperature_in_celsius)?;
    let mass_flow_in_kg_per_second = pumped.mass_flow_in_kg_per_second;
    let supply_temperature_in_celsius = throttled_supply_temperature_c(
        pumped.supply_temperature_in_celsius,
        request.return_temperature_in_celsius,
        request.supply_temperature_set_in_celsius,
    );
    fluid_stream_carrying(
        mass_flow_in_kg_per_second,
        supply_temperature_in_celsius,
        request.return_temperature_in_celsius,
    )
}

/// `DistrictHeating._calculate_space_heating_outputs`: lift the distribution system's flow, limited by the load.
///
/// Python's power is `m * c * dT` in that order. When it exceeds the available load, the power becomes that load and
/// the achieved lift is what the load carries at that flow; otherwise the lift is the one the controller asked for.
/// The energy is `power * seconds_per_timestep / 3600`, as Python writes it.
///
/// # Errors
/// A `ZeroDivisionError` refusal where Python's float division by a zero flow raises one.
pub fn calculate_space_heating_outputs(
    request: &SpaceHeatingRequest,
    seconds_per_timestep: i64,
) -> Result<SpaceHeatingCircuit, Refusal> {
    let specific_heat_in_joule_per_kg_per_kelvin = WATER_SPECIFIC_HEAT_J_PER_KG_K;
    let mut thermal_power_delivered_in_w = request.water_mass_flow_rate_in_kg_per_s
        * specific_heat_in_joule_per_kg_per_kelvin
        * request.delta_temperature_needed_in_celsius;
    let water_output_temperature_deg_c = if thermal_power_delivered_in_w > request.available_load_in_w {
        thermal_power_delivered_in_w = request.available_load_in_w;
        let delta_temperature_achieved = py_div(
            thermal_power_delivered_in_w,
            request.water_mass_flow_rate_in_kg_per_s * specific_heat_in_joule_per_kg_per_kelvin,
        )?;
        request.water_input_temperature_deg_c + delta_temperature_achieved
    } else {
        request.water_input_temperature_deg_c + request.delta_temperature_needed_in_celsius
    };
    let thermal_energy_delivered_in_watt_hour =
        thermal_power_delivered_in_w * seconds_per_timestep as f64 / JOULES_PER_WATT_HOUR;
    Ok(SpaceHeatingCircuit {
        thermal_power_in_watt: thermal_power_delivered_in_w,
        thermal_energy_in_watt_hour: thermal_energy_delivered_in_watt_hour,
        supply_temperature_in_celsius: water_output_temperature_deg_c,
        mass_flow_in_kg_per_second: request.water_mass_flow_rate_in_kg_per_s,
    })
}

/// `DistrictHeating._check_delta_temperature`: refuse a negative or implausibly large lift in K.
///
/// A NaN fails both comparisons and passes, as Python's does. Only the too-high refusal names the timestep.
///
/// # Errors
/// A `ValueError` refusal with Python's message, including Python's spelling of the lift.
pub fn check_delta_temperature(delta_temperature: f64, timestep: i64) -> Result<(), Refusal> {
    if delta_temperature < 0.0 {
        return Err(Refusal::value_error(format!(
            "Delta temperature is {} °Cbut it should not be negative because district heating cannot provide cooling. Please check your district heating controller.",
            py_float_repr(delta_temperature)
        )));
    }
    if delta_temperature > MAXIMAL_PLAUSIBLE_LIFT_IN_KELVIN {
        return Err(Refusal::value_error(format!(
            "Delta temperature is {} °C in timestep {timestep}.This is way too high. ",
            py_float_repr(delta_temperature)
        )));
    }
    Ok(())
}

/// What `DistrictHeating.__init__` derives from its realized configuration and the run's parameters.
#[derive(Debug, Clone, PartialEq)]
pub struct DistrictHeatingConstruction {
    /// `self.config` (and `self.district_heating_config`): the realized configuration.
    pub config: DistrictHeatingConfig,
    /// `self.hot_water_pump`: the fixed-lift pump built over the hot-water design lift, without flow bounds.
    pub hot_water_pump: FixedLiftPump,
    /// `self.my_simulation_parameters.seconds_per_timestep`: the step length, in s, a Python `int`.
    pub seconds_per_timestep: i64,
}

impl DistrictHeatingConstruction {
    /// `DistrictHeating.__init__`: build the hot-water pump, then refuse a pumping space-heating loop.
    ///
    /// Python builds the pump before it checks `pumps_space_heating_loop`, then declares its fluid loops (the wiring
    /// is checked before the hand-over is written) and its ports; `i_prepare_simulation` is `pass`. The component's
    /// runtime name comes from the hand-over, which is the name Python's identity gave it.
    ///
    /// # Errors
    /// A `ValueError` refusal with Python's message when the configuration asks for a space-heating pump, or the
    /// pump's own refusal if its design lift or bounds were unusable.
    pub fn from_config(
        config: DistrictHeatingConfig,
        parameters: &SimulationParameters,
        component_name: &str,
    ) -> Result<Self, Refusal> {
        let hot_water_pump = FixedLiftPump::new(
            DHW_PUMP_DESIGN_LIFT_IN_KELVIN,
            NO_SMALLEST_MASS_FLOW_IN_KG_PER_SECOND,
            NO_LARGEST_MASS_FLOW_IN_KG_PER_SECOND,
        )?;
        if config.pumps_space_heating_loop {
            return Err(Refusal::value_error(format!(
                "{component_name}: pumps_space_heating_loop is true, but the district-heating substation has no \
                 space-heating pump: it heats the flow the heat distribution system pumps. Leave it false and let the \
                 heat distribution system pump the loop (pumps_the_distribution_loop)."
            )));
        }
        Ok(Self { config, hot_water_pump, seconds_per_timestep: parameters.seconds_per_timestep })
    }
}

/// `DistrictHeating` as a whole component: its configuration, its pump, the step length and its ports.
///
/// The substation keeps no state between steps, so save and restore do nothing and the debug state is empty.
#[derive(Debug, Clone)]
pub struct DistrictHeatingTwin {
    /// `self.config`: the realized configuration the circuits read their connected load from.
    pub(crate) config: DistrictHeatingConfig,
    /// `self.hot_water_pump`: the fixed-lift pump built in `__init__`.
    pub(crate) hot_water_pump: FixedLiftPump,
    /// `self.my_simulation_parameters.seconds_per_timestep`: the step length, in s.
    pub(crate) seconds_per_timestep: i64,
    /// The five inputs declared in every configuration, bound to their positions.
    inputs: DistrictHeatingInputs,
    /// The three hot-water inputs, bound only when the configuration prepares domestic hot water.
    pub(crate) hot_water_inputs: Option<HotWaterInputs>,
    /// The nine outputs, bound to their positions.
    outputs: DistrictHeatingOutputs,
}

impl DistrictHeatingTwin {
    /// `DistrictHeating.i_prepare_simulation`, which is Python's `pass`.
    fn i_prepare_simulation() {}

    /// `DualCircuitHotWater.return_temperature_in_celsius`: the tank's step mean, or 0 °C without a tank.
    fn hot_water_return_temperature(&self, inputs: &[f64]) -> f64 {
        DualCircuitHotWater::return_temperature_in_celsius(
            inputs,
            self.hot_water_inputs.map(|ports| ports.water_input_temperature_dhw),
        )
    }

    /// `DistrictHeating.hot_water_circuit_of_step`: check the lift, then run the hot-water circuit.
    ///
    /// Python builds the call's keyword arguments in order: the return, the lift and then the set temperature. A
    /// substation without hot-water preparation has no set-temperature channel, so the attribute lookup there raises
    /// `AttributeError` after the lift passed its check.
    ///
    /// # Errors
    /// A `ValueError`, `AttributeError` or a hydronics refusal where Python raises one.
    fn hot_water_circuit_of_step(&self, inputs: &[f64], timestep: i64) -> Result<FluidStream, Refusal> {
        let lift_in_kelvin = self.inputs.delta_temperature_for_dhw.value(inputs);
        check_delta_temperature(lift_in_kelvin, timestep)?;
        let return_temperature_in_celsius = self.hot_water_return_temperature(inputs);
        let Some(hot_water_inputs) = self.hot_water_inputs else {
            return Err(Refusal::new(
                "AttributeError",
                "'DistrictHeating' object has no attribute 'supply_temperature_set_for_dhw_in_celsius_channel'",
            ));
        };
        let supply_temperature_set_in_celsius =
            hot_water_inputs.supply_temperature_set_for_dhw_in_celsius.value(inputs);
        hot_water_circuit(&HotWaterCircuitRequest {
            return_temperature_in_celsius,
            lift_in_kelvin,
            supply_temperature_set_in_celsius,
            connected_load_in_watt: self.config.connected_load_in_w,
            pump: self.hot_water_pump,
        })
    }

    /// `DistrictHeating.space_heating_circuit_of_step`: check the lift, take the load the hot water leaves, and run
    /// the space-heating circuit on the distribution system's flow.
    ///
    /// In the parallel mode the hot water takes its heat first; a connected load of 0 W or less left over is
    /// refused. Other space-heating modes get the whole connected load.
    ///
    /// # Errors
    /// A `ValueError` refusal for an implausible lift or a hot-water load that leaves nothing for space heating.
    fn space_heating_circuit_of_step(
        &self,
        inputs: &[f64],
        timestep: i64,
        heating_mode: HeatingMode,
        hot_water_power_in_watt: f64,
    ) -> Result<SpaceHeatingCircuit, Refusal> {
        let lift_in_kelvin = self.inputs.delta_temperature_for_sh.value(inputs);
        check_delta_temperature(lift_in_kelvin, timestep)?;
        let connected_load_in_watt = self.config.connected_load_in_w;
        let available_load_in_watt = if heating_mode == HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel {
            if connected_load_in_watt - hot_water_power_in_watt <= 0.0 {
                return Err(Refusal::value_error(format!(
                    "Thermal load for DHW {}W is equal or higher than maximal connected load {}. ",
                    py_float_repr(hot_water_power_in_watt),
                    py_float_repr(connected_load_in_watt)
                )));
            }
            connected_load_in_watt - hot_water_power_in_watt
        } else {
            connected_load_in_watt
        };
        calculate_space_heating_outputs(
            &SpaceHeatingRequest {
                water_mass_flow_rate_in_kg_per_s: self.inputs.water_input_mass_flow_rate_sh.value(inputs),
                delta_temperature_needed_in_celsius: lift_in_kelvin,
                water_input_temperature_deg_c: self.inputs.water_input_temperature_sh.value(inputs),
                available_load_in_w: available_load_in_watt,
            },
            self.seconds_per_timestep,
        )
    }

    /// `DistrictHeating.publish_circuits`: publish both circuits and the heat drawn from the network.
    ///
    /// The hot-water energy is `power * seconds_per_timestep / 3600`, evaluated in Python's order, and the drawn
    /// heat is that energy plus the space-heating circuit's energy, hot water first.
    fn publish_circuits(&self, outputs: &mut Outputs, space_heating: &SpaceHeatingCircuit, hot_water: FluidStream) {
        let hot_water_energy_in_watt_hour = hot_water.2 * self.seconds_per_timestep as f64 / JOULES_PER_WATT_HOUR;
        let ports = self.outputs;
        outputs.set(ports.thermal_output_power_dhw, hot_water.2);
        outputs.set(ports.thermal_output_energy_dhw, hot_water_energy_in_watt_hour);
        outputs.set(ports.water_output_temperature_dhw, hot_water.1);
        outputs.set(ports.water_mass_flow_dhw_output, hot_water.0);
        outputs.set(ports.thermal_output_power_sh, space_heating.thermal_power_in_watt);
        outputs.set(ports.thermal_output_energy_sh, space_heating.thermal_energy_in_watt_hour);
        outputs.set(ports.water_output_temperature_sh, space_heating.supply_temperature_in_celsius);
        outputs.set(ports.water_mass_flow_sh_output, space_heating.mass_flow_in_kg_per_second);
        outputs
            .set(ports.district_heat_drawn, hot_water_energy_in_watt_hour + space_heating.thermal_energy_in_watt_hour);
    }
}

/// The post-processing methods, `Component`'s refusing defaults until the twin ports its class's own (bead
/// 4fhq.37.3).
impl hisim_postprocessing::ComponentKpis for DistrictHeatingTwin {}

impl Component for DistrictHeatingTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let parameters = handover.parameters()?;
        let config = DistrictHeatingConfig::from_fields(&handover.config)?;
        let construction = DistrictHeatingConstruction::from_config(config, parameters, &handover.component_name)?;
        let inputs = DistrictHeatingInputs::bind(handover)?;
        let outputs = DistrictHeatingOutputs::bind(handover)?;
        let hot_water_inputs = if construction.config.with_domestic_hot_water_preparation {
            Some(HotWaterInputs::bind(handover)?)
        } else {
            None
        };
        Self::i_prepare_simulation();
        Ok(Self {
            config: construction.config,
            hot_water_pump: construction.hot_water_pump,
            seconds_per_timestep: construction.seconds_per_timestep,
            inputs,
            hot_water_inputs,
            outputs,
        })
    }

    fn simulate(&mut self, step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        if step.force_convergence {
            return Ok(());
        }
        let heating_mode = HeatingMode::from_value(self.inputs.heating_mode.value(inputs))?;
        let hot_water = if CHARGING_MODES.contains(&heating_mode) {
            self.hot_water_circuit_of_step(inputs, step.timestep)?
        } else if heating_mode == HeatingMode::SpaceHeating || heating_mode == HeatingMode::Off {
            fluid_stream_idle(self.hot_water_return_temperature(inputs))
        } else {
            return Err(Refusal::value_error("Unknown heating mode"));
        };
        let space_heating = if heating_mode == HeatingMode::SpaceHeating
            || heating_mode == HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel
        {
            self.space_heating_circuit_of_step(inputs, step.timestep, heating_mode, hot_water.2)?
        } else {
            SpaceHeatingCircuit::idle(self.inputs.water_input_temperature_sh.value(inputs))
        };
        self.publish_circuits(outputs, &space_heating, hot_water);
        Ok(())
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
