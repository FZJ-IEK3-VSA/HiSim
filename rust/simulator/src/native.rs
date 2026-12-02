//! Native twins in the loop: an object-safe wrapper over `hisim_component::Component`, a registry and one component's calls.
//!
//! `hisim_component::Component` is deliberately `Sized`, so it cannot be held as a trait object. [`TwinObject`] erases a
//! concrete twin type behind only the methods the loop calls, and [`TwinRegistry`] maps a registered name to its
//! constructor from a hand-over. [`NativeComponent`] owns the twin and the buffers of one call, so a pass gathers
//! inputs and scatters outputs without allocating.

use std::collections::BTreeMap;

use hisim_battery::BatteryTwin;
use hisim_building::BuildingTwin;
use hisim_component::{Component, Declaration, Fields, Handover, Outputs, Refusal, SimulationParameters, Step};
use hisim_config::{ClassCode, Contribution, FunctionLaw};
use hisim_dhw_storage::DhwStorageTwin;
use hisim_electricity_meter::ElectricityMeterTwin;
use hisim_ems::EmsTwin;
use hisim_heat_distribution::HeatDistributionTwin;
use hisim_heat_distribution_controller::HeatDistributionControllerTwin;
use hisim_heat_pump::HeatPumpTwin;
use hisim_heat_pump_controller_dhw::HeatPumpControllerDhwTwin;
use hisim_heat_pump_controller_sh::HeatPumpControllerShTwin;
use hisim_heating_curve::HeatingCurveTwin;
use hisim_hot_water_storage::HotWaterStorageTwin;
use hisim_pv_system::PvSystemTwin;
use hisim_utsp_connector::UtspConnectorTwin;
use hisim_weather::WeatherTwin;

/// The object-safe view of one [`Component`] that the loop needs; `Component` itself is `Sized`.
pub(crate) trait TwinObject {
    /// One `i_simulate`, writing into the reused outputs.
    fn simulate(&mut self, step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal>;

    /// `i_save_state`.
    fn save_state(&mut self);

    /// `i_restore_state`.
    fn restore_state(&mut self);

    /// The sim repository entries the twin publishes once built (D20).
    fn published(&self) -> Vec<(String, serde_json::Value)>;
}

impl<T: Component> TwinObject for T {
    fn simulate(&mut self, step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        T::simulate(self, step, inputs, outputs)
    }

    fn save_state(&mut self) {
        T::save_state(self);
    }

    fn restore_state(&mut self) {
        T::restore_state(self);
    }

    fn published(&self) -> Vec<(String, serde_json::Value)> {
        T::published(self)
    }
}

/// A constructor of an erased twin from the hand-over Python wrote for it.
type TwinConstructor = fn(&Handover) -> Result<Box<dyn TwinObject>, Refusal>;

/// `Component::declare` of a twin type: its ports from its realized configuration and the run's parameters.
type TwinDeclare = fn(&Fields, &SimulationParameters) -> Result<Declaration, Refusal>;

/// One registered twin: what `hisim.rust_engine.twins.TWINS` says of it, and its constructor and declaration.
#[derive(Debug, Clone, Copy)]
pub struct TwinSpec {
    /// The registered name, such as `heat_pump`.
    pub name: &'static str,
    /// `TwinSpec.class_path`: the mirrored Python class, `module.ClassName`.
    pub class_path: &'static str,
    /// `TwinSpec.publishes`: the sim repository keys the component publishes while it prepares (D20).
    pub publishes: &'static [&'static str],
    /// `TwinSpec.reads`: the sim repository keys its hand-over carries (D20).
    pub reads: &'static [&'static str],
    /// Whether the Python class is a `DynamicComponent`, whose hand-over carries its ports as wired.
    pub dynamic: bool,
    /// The twin's constructor from its hand-over.
    construct: TwinConstructor,
    /// The twin's `Component::declare`.
    declare: TwinDeclare,
}

impl TwinSpec {
    /// One twin of type `T` under its Python name and class, publishing and reading no repository entry.
    fn of<T: Component + 'static>(name: &'static str, class_path: &'static str) -> Self {
        Self {
            name,
            class_path,
            publishes: &[],
            reads: &[],
            dynamic: false,
            construct: construct::<T>,
            declare: T::declare,
        }
    }

    /// The same twin, a `DynamicComponent` in Python.
    const fn dynamic(mut self) -> Self {
        self.dynamic = true;
        self
    }

    /// The same twin, publishing these repository keys.
    const fn publishing(mut self, keys: &'static [&'static str]) -> Self {
        self.publishes = keys;
        self
    }

    /// The same twin, reading these repository keys.
    const fn reading(mut self, keys: &'static [&'static str]) -> Self {
        self.reads = keys;
        self
    }

    /// `Component::declare` of the twin's type.
    ///
    /// # Errors
    /// The twin's refusal of the configuration, or `NotImplementedError` for a twin that does not declare yet.
    pub fn declare(&self, config: &Fields, parameters: &SimulationParameters) -> Result<Declaration, Refusal> {
        (self.declare)(config, parameters)
    }

    /// Build the twin from its hand-over and return the repository entries it publishes (D20).
    ///
    /// # Errors
    /// The twin's own first refusal from the hand-over.
    pub fn published_after_construction(
        &self,
        handover: &Handover,
    ) -> Result<Vec<(String, serde_json::Value)>, Refusal> {
        Ok((self.construct)(handover)?.published())
    }
}

/// `Weather.SERIES_ARTIFACT_KEY`: the weather's key digest, which the building and the PV put into their keys (D20).
const WEATHER_SERIES_ARTIFACT_KEY: &str = "weather_series_artifact_key";

/// The twins the loop can construct natively, by registered name.
///
/// A registry is built per loop, not held in a static: it holds no state between simulations.
#[derive(Debug, Clone)]
pub struct TwinRegistry {
    /// The twins, by registered name; a `BTreeMap` makes the reported names stable.
    twins: BTreeMap<&'static str, TwinSpec>,
}

impl TwinRegistry {
    /// The registry of every twin this loop runs natively, under the names and classes
    /// `hisim.rust_engine.twins.TWINS` gives them: the weather, the occupancy, the heat pump and its two controllers,
    /// the heating curve, the heat distribution system and its controller, the building, the hot-water tank, the
    /// space-heating buffer, the energy manager, the electricity meter, the battery and the PV system.
    pub fn standard() -> Self {
        let specs = [
            TwinSpec::of::<BatteryTwin>("battery", "hisim.components.advanced_battery_bslib.Battery"),
            TwinSpec::of::<BuildingTwin>("building", "hisim.components.building.building.Building")
                .dynamic()
                .reading(&[WEATHER_SERIES_ARTIFACT_KEY]),
            TwinSpec::of::<DhwStorageTwin>("dhw_storage", "hisim.components.simple_water_storage.SimpleDHWStorage"),
            TwinSpec::of::<ElectricityMeterTwin>("electricity_meter", "hisim.components.electricity_meter.ElectricityMeter")
                .dynamic(),
            TwinSpec::of::<EmsTwin>(
                "ems",
                "hisim.components.controller_l2_energy_management_system.L2GenericEnergyManagementSystem",
            )
            .dynamic(),
            TwinSpec::of::<HeatDistributionTwin>(
                "heat_distribution",
                "hisim.components.heat_distribution_system.HeatDistribution",
            ),
            TwinSpec::of::<HeatDistributionControllerTwin>(
                "heat_distribution_controller",
                "hisim.components.heat_distribution_system.HeatDistributionController",
            ),
            TwinSpec::of::<HeatPumpTwin>(
                "heat_pump",
                "hisim.components.more_advanced_heat_pump.heat_pump.MoreAdvancedHeatPumpHPLib",
            ),
            TwinSpec::of::<HeatPumpControllerDhwTwin>(
                "heat_pump_controller_dhw",
                "hisim.components.more_advanced_heat_pump.controller_dhw.MoreAdvancedHeatPumpHPLibControllerDHW",
            ),
            TwinSpec::of::<HeatPumpControllerShTwin>(
                "heat_pump_controller_sh",
                "hisim.components.more_advanced_heat_pump.controller_space_heating.MoreAdvancedHeatPumpHPLibControllerSpaceHeating",
            ),
            TwinSpec::of::<HeatingCurveTwin>("heating_curve", "hisim.components.heating_curve.HeatingCurveController"),
            TwinSpec::of::<HotWaterStorageTwin>(
                "hot_water_storage",
                "hisim.components.simple_water_storage.SimpleHotWaterStorage",
            ),
            TwinSpec::of::<PvSystemTwin>("pv_system", "hisim.components.generic_pv_system.PVSystem")
                .reading(&[WEATHER_SERIES_ARTIFACT_KEY]),
            TwinSpec::of::<UtspConnectorTwin>(
                "utsp_connector",
                "hisim.components.loadprofilegenerator_utsp_connector.UtspLpgConnector",
            ),
            TwinSpec::of::<WeatherTwin>("weather", "hisim.components.weather.Weather")
                .publishing(&[WEATHER_SERIES_ARTIFACT_KEY]),
        ];
        Self { twins: specs.into_iter().map(|spec| (spec.name, spec)).collect() }
    }

    /// The registered names, in alphabetical order.
    pub fn names(&self) -> impl Iterator<Item = &'static str> + '_ {
        self.twins.keys().copied()
    }

    /// Whether a plan may name this twin.
    pub fn contains(&self, name: &str) -> bool {
        self.twins.contains_key(name)
    }

    /// Every registered twin, by name.
    pub fn specs(&self) -> impl Iterator<Item = &TwinSpec> + '_ {
        self.twins.values()
    }

    /// The twin mirroring a Python class, by its dotted path (`TwinSpec.mirrors`), or `None`.
    pub fn for_class(&self, class_path: &str) -> Option<&TwinSpec> {
        self.twins.values().find(|spec| spec.class_path == class_path)
    }

    /// Build a twin from its registered name and hand-over.
    ///
    /// # Errors
    /// A `ValueError` refusal if the name is not registered, or the twin's own first refusal from the hand-over.
    pub(crate) fn construct(&self, name: &str, handover: &Handover) -> Result<Box<dyn TwinObject>, Refusal> {
        let spec = self.twins.get(name).ok_or_else(|| {
            Refusal::value_error(format!(
                "The native twin {name} is not registered; registered: {:?}.",
                self.names().collect::<Vec<_>>()
            ))
        })?;
        (spec.construct)(handover)
    }
}

impl Default for TwinRegistry {
    /// The standard registry, so a caller can use `TwinRegistry::default()`.
    fn default() -> Self {
        Self::standard()
    }
}

impl ClassCode for TwinRegistry {
    /// One field's function law, by the manifest's field and dotted Python name.
    fn function_law(&self, config_class: &str, field: &str, function_name: &str) -> Result<FunctionLaw, Refusal> {
        match (field, function_name) {
            (
                "technical_room_location",
                "hisim.components.building.config._technical_room_location_of_the_tabula_row",
            ) => Ok(hisim_building::config::_technical_room_location_of_the_tabula_row),
            ("power_in_watt", "hisim.components.generic_pv_system.config._rooftop_power_in_watt") => {
                Ok(hisim_pv_system::config::_rooftop_power_in_watt)
            }
            (
                "set_heating_threshold_outside_temperature_in_celsius",
                "hisim.components.heating_curve.HeatingCurveControllerConfig.<lambda>",
            ) => Ok(hisim_heating_curve::config::heating_threshold_law),
            (
                "volume_heating_water_storage_in_liter",
                "hisim.components.simple_water_storage._buffer_volume_in_liter",
            ) => Ok(hisim_hot_water_storage::simple_water_storage::_buffer_volume_in_liter),
            _ => Err(not_ported("function law", function_name, config_class)),
        }
    }

    /// One contribution, by its position in `SIZING_CONTRIBUTIONS` and its dotted Python name.
    fn contribution(&self, config_class: &str, position: usize, function_name: &str) -> Result<Contribution, Refusal> {
        match (position, function_name) {
            (0, "hisim.components.building.config.BuildingConfig.sizing_facts") => {
                Ok(hisim_building::config::BuildingConfig::sizing_facts)
            }
            (0, "hisim.components.weather.config.WeatherConfig.identity_facts") => {
                Ok(hisim_weather::config::WeatherConfig::identity_facts)
            }
            (1, "hisim.components.weather.config.WeatherConfig.design_temperature_facts") => {
                Ok(hisim_weather::config::WeatherConfig::design_temperature_facts)
            }
            (
                0,
                "hisim.components.loadprofilegenerator_utsp_connector.UtspLpgConnectorConfig.identity_facts",
            ) => Ok(hisim_utsp_connector::loadprofilegenerator_utsp_connector::UtspLpgConnectorConfig::identity_facts),
            (0, "hisim.components.generic_pv_system.config.PVSystemConfig.<lambda>") => {
                Ok(hisim_pv_system::config::PVSystemConfig::peak_power_contribution)
            }
            (
                0,
                "hisim.components.heat_distribution_system.HeatDistributionControllerConfig.sizing_facts",
            ) => Ok(
                hisim_heat_distribution_controller::heat_distribution_system::HeatDistributionControllerConfig::sizing_facts,
            ),
            (
                0,
                "hisim.components.more_advanced_heat_pump.heat_pump.MoreAdvancedHeatPumpHPLibConfig.sizing_facts",
            ) => Ok(hisim_heat_pump::heat_pump::MoreAdvancedHeatPumpHPLibConfig::sizing_facts),
            _ => Err(not_ported("contribution", function_name, config_class)),
        }
    }
}

/// The refusal of a class whose sizing code a system needs but the Rust twins do not carry yet.
fn not_ported(what: &str, name: &str, config_class: &str) -> Refusal {
    Refusal::new("NotImplementedError", format!("the sizing {what} {name} of {config_class} is not ported to Rust."))
}

/// Build a twin of type `T` from its hand-over, erased behind [`TwinObject`].
///
/// # Errors
/// The twin's refusal if a hand-over field is missing, mistyped or describes a configuration it does not mirror.
fn construct<T: Component + 'static>(handover: &Handover) -> Result<Box<dyn TwinObject>, Refusal> {
    Ok(Box::new(T::from_handover(handover)?))
}

/// One component the loop runs natively, with the buffers of one call reused from pass to pass.
pub(crate) struct NativeComponent {
    /// The concrete twin, behind its object-safe view.
    twin: Box<dyn TwinObject>,
    /// The outputs of the last call; unset before every call.
    outputs: Outputs,
    /// The inputs of the last call, in the plan's `input_sources` order.
    inputs: Vec<f64>,
    /// The slot of each input, or `None` for an unconnected one.
    input_sources: Vec<Option<usize>>,
    /// The slot of each output, in the hand-over's `output_names` order.
    output_slots: Vec<usize>,
}

impl NativeComponent {
    /// Build a native component from its erased twin, hand-over and the plan's slots.
    pub(crate) fn new(
        twin: Box<dyn TwinObject>,
        handover: &Handover,
        input_sources: Vec<Option<usize>>,
        output_slots: Vec<usize>,
    ) -> Self {
        Self {
            twin,
            outputs: Outputs::new(handover.output_names.len()),
            inputs: vec![0.0; input_sources.len()],
            input_sources,
            output_slots,
        }
    }

    /// `i_save_state`, once at the start of a time step.
    pub(crate) fn save_state(&mut self) {
        self.twin.save_state();
    }

    /// Restore state, gather the inputs, run one step and scatter only the outputs the twin set.
    ///
    /// # Errors
    /// The twin's refusal, unchanged, where its Python step would raise.
    pub(crate) fn call(&mut self, step: Step, values: &mut [f64]) -> Result<(), Refusal> {
        self.twin.restore_state();
        for (input, source) in self.inputs.iter_mut().zip(&self.input_sources) {
            *input = source.map_or(0.0, |slot| values[slot]);
        }
        self.outputs.clear();
        self.twin.simulate(step, &self.inputs, &mut self.outputs)?;
        for (&slot, output) in self.output_slots.iter().zip(self.outputs.values()) {
            if let Some(value) = output {
                values[slot] = *value;
            }
        }
        Ok(())
    }
}
