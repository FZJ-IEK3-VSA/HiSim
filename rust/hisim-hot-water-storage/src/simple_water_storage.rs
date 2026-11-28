//! HiSim's space-heating buffer `SimpleHotWaterStorage` in plain Rust, mirroring
//! `hisim/components/simple_water_storage.py`: the component's `i_simulate`, `i_save_state` and `i_restore_state`,
//! the surroundings and calculation helpers of its base class `SimpleWaterStorage`, the state dataclass and the
//! `StartOfStepNodeStep` result.
//!
//! The step chooses one of three models once, when the hand-over is read: the iterated mixed node
//! (`hisim.hydronics.MixedNode.step`), the start-of-step node (`start_of_step_node_step`), both of them followed by
//! `publish_node_step`, or the older mass-mixing law (`simulate_stratification_path`). `hisim/hydronics.py` is the
//! shared crate `hisim-hydronics`, which this module calls for `mixed_node_step`, `circuit_power_w` and the water
//! constants; `hisim/components/configuration.py`'s water properties are the same `Water.SPECIFIC_HEAT_J_PER_KG_K`.
//!
//! Every expression keeps Python's order of operations. Every value the step reads from the component after
//! `__init__` comes from the hand-over's attributes, which hold the results of `build()`: the mass, the surface, the
//! loss coefficient, the heat capacity, the mixing factors and the step length.

use hisim_hydronics::engine as hydronics;
use hisim_twin::numbers::fsum;
use hisim_twin::state::StateField;
use hisim_twin::{Handover, InputPort, Kind, Memento, Outputs, Refusal, StateRecord, StateValue, Step, Twin};

use crate::ports::{
    EndOfStepWithoutCircuitOutputs, GeneratorInputs, StorageInputs, StorageOutputs, INDOOR_AIR_TEMPERATURE_IN_CELSIUS,
    OUTSIDE_AIR_TEMPERATURE_IN_CELSIUS, UNHEATED_CELLAR_TEMPERATURE_IN_CELSIUS,
};
use crate::NUMBER_OF_CIRCUITS;

/// `PositionHotWaterStorageInSystemSetup.PARALLEL_TO_HEAT_SOURCE`: the buffer has four generator inputs.
pub const PARALLEL_TO_HEAT_SOURCE: &str = "PARALLEL_TO_HEAT_SOURCE";

/// `start_of_step_node_step`'s default `heat_drawn_w`, in W: this buffer draws heat through circuits only.
pub const HEAT_DRAWN_IN_WATT: f64 = 0.0;

/// The state value outside the state dataclass that `publish_node_step` and `i_doublecheck` read, by its snapshot path.
pub const MEAN_WATER_TEMPERATURE_PATH: &str = "mean_water_temperature_in_water_storage_in_celsius";

hisim_twin::state_record! {
    /// `SimpleWaterStorageState`: the buffer's temperature, its loss of temperature and its standby loss between steps.
    ///
    /// Python initialises `temperature_loss_in_celsius_per_timestep` with the int 0 but declares it a float, so the
    /// hand-over's `state_types` says float and `get_state` reports it as one.
    pub struct SimpleWaterStorageState {
        /// The buffer's temperature at the start of the step, in °C.
        mean_water_temperature_in_celsius: f64,
        /// The temperature the buffer lost over the last step, in K.
        temperature_loss_in_celsius_per_timestep: f64,
        /// The standby loss of the last step, in W.
        heat_loss_in_watt: f64,
    }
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

impl Twin for HotWaterStorageTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let attributes = &handover.attributes;
        let parallel = attributes.str("position_hot_water_storage_in_system")? == PARALLEL_TO_HEAT_SOURCE;
        let heat_exchanger_is_present = attributes.bool("heat_exchanger_is_present")?;
        let seconds_per_timestep = handover.seconds_per_timestep as f64;
        let heat_capacity_in_joule_per_kelvin = attributes.f64("heat_capacity_in_joule_per_kelvin")?;
        let heat_loss_coefficient_in_watt_per_kelvin = attributes.f64("heat_loss_coefficient_in_watt_per_kelvin")?;
        if heat_exchanger_is_present {
            // `SimpleHotWaterStorage.__init__` checks the node's constants once, when the component is built.
            hydronics::check_constants(
                heat_loss_coefficient_in_watt_per_kelvin,
                seconds_per_timestep,
                heat_capacity_in_joule_per_kelvin,
            )?;
        }
        handover.check_state_kinds("", &[(MEAN_WATER_TEMPERATURE_PATH, Kind::Float)])?;
        let inputs = StorageInputs::bind(handover)?;
        let surrounding_temperature = surrounding_temperature_port(handover, &inputs)?;
        Ok(Self {
            seconds_per_timestep,
            heat_capacity_in_joule_per_kelvin,
            heat_loss_coefficient_in_watt_per_kelvin,
            water_mass_in_storage_in_kg: attributes.f64("water_mass_in_storage_in_kg")?,
            storage_surface_in_m2: attributes.f64("storage_surface_in_m2")?,
            heat_transfer_coefficient_in_watt_per_m2_per_kelvin: attributes
                .f64("heat_transfer_coefficient_in_watt_per_m2_per_kelvin")?,
            factor_for_water_storage_portion: attributes.f64("factor_for_water_storage_portion")?,
            factor_for_water_input_portion: attributes.f64("factor_for_water_input_portion")?,
            heat_exchanger_is_present,
            runs_start_of_step_node: attributes.bool("runs_start_of_step_node")?,
            parallel,
            releases_into_heated_zone: handover.extra.bool("releases_into_heated_zone")?,
            state: Memento::from_attributes(handover)?,
            mean_water_temperature_in_water_storage_in_celsius: attributes.f64_or_nan(MEAN_WATER_TEMPERATURE_PATH)?,
            inputs,
            generator_inputs: parallel.then(|| GeneratorInputs::bind(handover)).transpose()?,
            surrounding_temperature,
            outputs: StorageOutputs::bind(handover)?,
            end_of_step_without_circuit_outputs: EndOfStepWithoutCircuitOutputs::bind(handover)?,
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
}

/// Bind the one of the three surrounding temperature inputs `hot_water_storage_extra` names.
///
/// # Errors
/// A `ValueError` refusal if the hand-over names an input Python's location-to-input mapping does not know.
fn surrounding_temperature_port(handover: &Handover, inputs: &StorageInputs) -> Result<InputPort, Refusal> {
    let name = handover.extra.str("surrounding_temperature_input_name")?;
    match name {
        INDOOR_AIR_TEMPERATURE_IN_CELSIUS => Ok(inputs.indoor_air_temperature_in_celsius),
        UNHEATED_CELLAR_TEMPERATURE_IN_CELSIUS => Ok(inputs.unheated_cellar_temperature_in_celsius),
        OUTSIDE_AIR_TEMPERATURE_IN_CELSIUS => Ok(inputs.outside_air_temperature_in_celsius),
        other => Err(Refusal::value_error(format!(
            "The hand-over of {} names {other} as its surrounding temperature input, which is none of {}, {} and {}.",
            handover.component_name,
            INDOOR_AIR_TEMPERATURE_IN_CELSIUS,
            UNHEATED_CELLAR_TEMPERATURE_IN_CELSIUS,
            OUTSIDE_AIR_TEMPERATURE_IN_CELSIUS,
        ))),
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
    use hisim_twin::{Handover, Outputs};
    use serde_json::{json, Value};

    /// A recorded hand-over of a 900 s buffer in an unheated space, parallel to its heat source.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// The example hand-over's ten inputs, in its `input_names` order: distribution return and flow, primary
    /// supply and flow, secondary supply and flow, controller state, indoor, cellar and outside temperature.
    const EXAMPLE_INPUTS: [f64; 10] = [31.0, 0.5, 45.0, 0.3, 60.0, 0.1, 1.0, 20.0, 12.0, 5.0];

    /// Parse and build a twin from a hand-over's JSON text.
    fn twin_from(json_text: &str) -> (Handover, HotWaterStorageTwin) {
        let handover = Handover::parse(json_text).expect("a readable hand-over");
        let twin = HotWaterStorageTwin::from_handover(&handover).expect("a buildable hand-over");
        (handover, twin)
    }

    /// Build a twin from the recorded hand-over with some of its values changed.
    fn twin_edited(edits: impl FnOnce(&mut Value)) -> (Handover, HotWaterStorageTwin) {
        let mut value: Value = serde_json::from_str(EXAMPLE).expect("the example is JSON");
        edits(&mut value);
        twin_from(&value.to_string())
    }

    /// The value an output of one call holds, by its Python name.
    fn output(handover: &Handover, outputs: &Outputs, name: &str) -> f64 {
        let index = handover.output_names.iter().position(|candidate| candidate == name).expect("declared");
        outputs.values()[index].expect("the step sets it")
    }

    /// One call of the twin on the given inputs.
    fn simulate(twin: &mut HotWaterStorageTwin, inputs: &[f64]) -> Outputs {
        let mut outputs = Outputs::new(23);
        twin.simulate(Step { timestep: 0, force_convergence: false }, inputs, &mut outputs).expect("a step");
        outputs
    }

    /// The state's initial int 0 is declared a float in Python, so the snapshot must report it as 0.0, not 0.
    #[test]
    fn the_initial_int_state_value_is_reported_as_a_float() {
        let (_, twin) = twin_from(EXAMPLE);
        let state = twin.get_state();
        let path = "state.temperature_loss_in_celsius_per_timestep";
        assert_eq!(state.iter().find(|(key, _)| key == path).map(|(_, value)| value), Some(&StateValue::Float(0.0)));
        assert_eq!(
            state.iter().find(|(key, _)| key == MEAN_WATER_TEMPERATURE_PATH).map(|(_, value)| value),
            Some(&StateValue::Float(35.0))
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

    /// An unknown controller state must raise Python's ValueError with its exact message, in the same place.
    #[test]
    fn an_unknown_controller_state_refuses_as_a_value_error() {
        let (handover, mut twin) = twin_edited(|value| {
            value["attributes"]["heat_exchanger_is_present"] = json!(false);
        });
        assert!(!twin.heat_exchanger_is_present);
        let mut inputs = EXAMPLE_INPUTS;
        inputs[handover.input_names.iter().position(|name| name == "State").expect("declared")] = 2.0;
        let mut outputs = Outputs::new(handover.output_names.len());
        let refusal = twin
            .simulate(Step { timestep: 0, force_convergence: false }, &inputs, &mut outputs)
            .expect_err("the state is neither 1 nor 0");
        assert_eq!(refusal.class_name, "ValueError");
        assert_eq!(refusal.message, "unknown storage controller state.");
        assert_eq!(refusal.python_message(), "ValueError: unknown storage controller state.");
    }

    /// The base class's `calculate_*` helpers keep Python's operation order, recorded from the reference.
    #[test]
    fn the_mass_mixing_helpers_match_python_values() {
        let masses = calculate_masses_of_water_flows(WaterMassFlowsRequest {
            water_mass_flow_rate_from_heat_generator_in_kg_per_second: 0.3,
            water_mass_flow_rate_of_secondary_side_in_kg_per_second: 0.5,
            seconds_per_timestep: 60.0,
        });
        assert_eq!(masses, (18.0, 30.0));
        let mean = calculate_mean_water_temperature_in_water_storage(MeanTemperatureRequest {
            water_temperature_input_of_secondary_side_in_celsius: 31.0,
            water_temperature_from_heat_generator_in_celsius: 45.0,
            mass_of_input_water_flows_from_heat_generator_in_kg: 18.0,
            mass_of_input_water_flows_of_secondary_side_in_kg: 30.0,
            water_mass_in_storage_in_kg: 248.0,
            previous_mean_water_temperature_in_water_storage_in_celsius: 35.0,
            water_temperature_from_secondary_heat_generator_in_celsius: 60.0,
            mass_of_input_water_flows_from_secondary_heat_generator_in_kg: 6.0,
        });
        assert_eq!(mean, 35.6953642384106);
        assert_eq!(calculate_thermal_energy_in_storage(248.0, 35.0), 10078.444444444445);
        assert_eq!(calculate_thermal_energy_of_water_flow(18.0, 10.0), 209.00000000000003);
        assert_eq!(calculate_thermal_energy_increase_or_decrease_in_storage(1000.0, 900.5), 99.5);
        assert_eq!(
            calculate_water_output_temperature(WaterOutputTemperatureRequest {
                mean_water_temperature_in_water_storage_in_celsius: 35.0,
                mixing_factor_water_input_portion: 0.9833333333333333,
                mixing_factor_water_storage_portion: 0.016666666666666666,
                water_input_temperature_in_celsius: 31.0,
            }),
            31.066666666666663
        );
        assert_eq!(
            calculate_thermal_power_of_water_flow(ThermalPowerRequest {
                water_mass_flow_in_kg_per_s: 0.3,
                water_temperature_cold_in_celsius: 35.0,
                water_temperature_hot_in_celsius: 45.0,
            }),
            12540.0
        );
        let request = HeatLossRequest {
            storage_surface_in_m2: 2.306587685805036,
            mean_water_temperature_in_water_storage_in_celsius: 35.123,
            heat_transfer_coefficient_in_watt_per_m2_per_kelvin: 2.0,
            ambient_temperature_in_celsius: 20.0,
            mass_in_storage_in_kg: 248.0,
        };
        assert_eq!(calculate_heat_loss_in_watt(&request), 69.7650511448591);
        assert_eq!(calculate_heat_loss_and_temperature_loss(request), (69.7650511448591, 6.729920815795175e-05));
    }

    /// The start-of-step node's heats, loss and end temperature at a recorded operating point.
    #[test]
    fn start_of_step_node_step_matches_python_values() {
        let node = start_of_step_node_step(&StartOfStepNodeRequest {
            t0_c: 35.0,
            inflows: [
                Inflow { mass_flow_kg_per_s: 0.3, temperature_c: 45.0 },
                Inflow { mass_flow_kg_per_s: 0.1, temperature_c: 60.0 },
                Inflow { mass_flow_kg_per_s: 0.5, temperature_c: 31.0 },
            ],
            ua_w_per_k: 6.194926100812472,
            t_amb_c: 12.0,
            dt_s: 900.0,
            heat_capacity_j_per_k: 1613177.7024,
            heat_drawn_w: HEAT_DRAWN_IN_WATT,
        })
        .expect("positive flows");
        assert_eq!(node.heat_in_j_per_inflow, [11286000.0, 9405000.0, -7524000.0]);
        assert_eq!(node.loss_j, 128234.97028681816);
        assert_eq!(node.heat_drawn_j, 0.0);
        assert_eq!(node.t_end_c, 43.08265884800838);
    }

    /// A left-to-right sum loses the small middle heat; `math.fsum` in the inflows' order keeps it.
    #[test]
    fn start_of_step_node_step_sums_exactly_in_the_inflows_order() {
        let node = start_of_step_node_step(&StartOfStepNodeRequest {
            t0_c: 35.0,
            inflows: [
                Inflow { mass_flow_kg_per_s: 1e10, temperature_c: 45.0 },
                Inflow { mass_flow_kg_per_s: 1.0, temperature_c: 35.000001 },
                Inflow { mass_flow_kg_per_s: 1e10, temperature_c: 25.0 },
            ],
            ua_w_per_k: 6.194926100812472,
            t_amb_c: 12.0,
            dt_s: 900.0,
            heat_capacity_j_per_k: 1613177.7024,
            heat_drawn_w: HEAT_DRAWN_IN_WATT,
        })
        .expect("positive flows");
        assert_eq!(node.heat_in_j_per_inflow, [3.762e17, 3.761999990501863, -3.762e17]);
        assert_eq!(node.t_end_c, 34.9205101780814);
        assert_ne!(node.t_end_c, 34.92050784603826); // what a left-to-right sum would give
    }

    /// The standby loss uses the location's temperature input and goes on that location's one loss output.
    #[test]
    fn surroundings_read_the_location_input_and_publish_on_its_output() {
        let (handover, mut twin) = twin_from(EXAMPLE);
        let outputs = simulate(&mut twin, &EXAMPLE_INPUTS);
        assert_eq!(output(&handover, &outputs, "SurroundingTemperatureInCelsius"), 12.0);
        assert_eq!(output(&handover, &outputs, "HeatToHeatedZoneInWatt"), 0.0);
        assert_eq!(output(&handover, &outputs, "HeatLossInWatt"), 142.48330031868684);

        let (heated, mut heated_twin) = twin_edited(|value| {
            value["surrounding_temperature_input_name"] = json!(INDOOR_AIR_TEMPERATURE_IN_CELSIUS);
            value["releases_into_heated_zone"] = json!(true);
        });
        let outputs = simulate(&mut heated_twin, &EXAMPLE_INPUTS);
        assert_eq!(output(&heated, &outputs, "SurroundingTemperatureInCelsius"), 20.0);
        let heated_zone_loss_in_joule = 6.194926100812472 * (35.0 - 20.0) * 900.0;
        assert_eq!(output(&heated, &outputs, "HeatToHeatedZoneInWatt"), heated_zone_loss_in_joule / 900.0);
        assert_eq!(output(&heated, &outputs, "HeatLossInWatt"), 0.0);
    }

    /// An input name that Python's location mapping does not know fails at construction, not with a default.
    #[test]
    fn an_unknown_surrounding_temperature_input_refuses_at_construction() {
        let handover = Handover::parse(&EXAMPLE.replace(
            "UnheatedCellarTemperatureInCelsius\",\n \"releases_into_heated_zone",
            "NoSuchTemperatureInput\",\n \"releases_into_heated_zone",
        ))
        .expect("a readable hand-over");
        let refusal = HotWaterStorageTwin::from_handover(&handover).expect_err("unknown name");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("NoSuchTemperatureInput"), "{refusal}");
    }

    /// A buffer in series has no generator inputs: its streams are (0, 0) and both generator flows are 0 kg/s.
    #[test]
    fn a_series_buffer_has_no_generator_streams_and_publishes_zero_flows() {
        let (handover, mut twin) = twin_edited(|value| {
            value["input_names"] = json!([
                "WaterTemperatureFromHeatDistribution",
                "WaterMassFlowRateFromHeatDistributionSystem",
                "State",
                "IndoorAirTemperatureInCelsius",
                "UnheatedCellarTemperatureInCelsius",
                "OutsideAirTemperatureInCelsius"
            ]);
            value["connected_inputs"] = json!([true, true, false, true, true, true]);
            value["attributes"]["position_hot_water_storage_in_system"] = json!("SERIES_TO_HEAT_SOURCE");
        });
        assert!(twin.generator_inputs.is_none());
        let outputs = simulate(&mut twin, &[31.0, 0.5, 0.0, 20.0, 12.0, 5.0]);
        assert_eq!(output(&handover, &outputs, "WaterMassFlowRateToHeatGenerator"), 0.0);
        assert_eq!(output(&handover, &outputs, "WaterMassFlowRateToSecondaryHeatGenerator"), 0.0);
        assert_eq!(output(&handover, &outputs, "ThermalEnergyFromHeatGenerator"), 0.0);
        assert_eq!(output(&handover, &outputs, "ThermalEnergyFromSecondaryHeatGenerator"), 0.0);
        assert_eq!(output(&handover, &outputs, "WaterTemperatureToHeatGenerator"), 35.0);
    }

    /// The model switch comes from the attributes, never from the length of a step: 60 s may be a
    /// start-of-step node and 900 s an iterated mixed node.
    #[test]
    fn the_attributes_choose_the_model_not_the_step_length() {
        let (short, mut short_twin) = twin_edited(|value| {
            value["seconds_per_timestep"] = json!(60);
            value["attributes"]["seconds_per_timestep"] = json!(60);
            value["attributes"]["runs_start_of_step_node"] = json!(true);
        });
        let outputs = simulate(&mut short_twin, &EXAMPLE_INPUTS);
        assert_eq!(output(&short, &outputs, "WaterTemperatureToHeatDistribution"), 35.0);

        let (long, mut long_twin) = twin_edited(|value| {
            value["attributes"]["runs_start_of_step_node"] = json!(false);
        });
        let outputs = simulate(&mut long_twin, &EXAMPLE_INPUTS);
        assert_eq!(output(&long, &outputs, "WaterTemperatureToHeatDistribution"), 37.239315750789864);
        assert_eq!(output(&long, &outputs, "WaterTemperatureAtEndOfStepInCelsius"), 38.37495652001368);
    }

    /// A small vessel at 900 s runs away without a clip or a refusal, as Python's start-of-step node does.
    #[test]
    fn a_diverging_buffer_stays_diverging() {
        let (handover, mut twin) = twin_edited(|value| {
            value["attributes"]["heat_capacity_in_joule_per_kelvin"] = json!(248793.59999999998);
            value["attributes"]["heat_loss_coefficient_in_watt_per_kelvin"] = json!(1.7815887402454624);
            value["surrounding_temperature_input_name"] = json!(INDOOR_AIR_TEMPERATURE_IN_CELSIUS);
            value["releases_into_heated_zone"] = json!(true);
        });
        let mut inputs = EXAMPLE_INPUTS;
        inputs[2] = 0.0;
        inputs[3] = 0.0;
        inputs[4] = 0.0;
        inputs[5] = 0.0;
        inputs[7] = 23.313846245729465;
        let expected =
            [4.682749363525236, 203.77397238690858, -1103.643892122837, 7482.075992869081, -48899.73424894453];
        for (timestep, want) in expected.into_iter().enumerate() {
            twin.save_state();
            twin.restore_state();
            let mut outputs = Outputs::new(handover.output_names.len());
            twin.simulate(Step { timestep: timestep as i64, force_convergence: false }, &inputs, &mut outputs)
                .expect("no clipping and no refusal");
            assert_eq!(output(&handover, &outputs, "WaterTemperatureAtEndOfStepInCelsius"), want);
            assert_eq!(twin.state.current.mean_water_temperature_in_celsius, want);
        }
    }
}
