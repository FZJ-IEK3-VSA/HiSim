//! Native twins in the loop: an object-safe wrapper over `hisim_component::Component`, a registry and one component's calls.
//!
//! `hisim_component::Component` is deliberately `Sized`, so it cannot be held as a trait object. [`TwinObject`] erases a
//! concrete twin type behind the methods the loop and the post-processing call, and [`TwinRegistry`] maps a registered
//! name to its constructor, declaration and post-processing code. [`NativeComponent`] owns the twin, its configuration
//! and the buffers of one call, so a pass gathers inputs and scatters outputs without allocating; after the run the
//! engine hands these very components back to the post-processing (`Loop::native_components_after_run`).

use std::cell::RefCell;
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
use hisim_postprocessing::{
    capital_cost_data, component_kpi_entries, CapexCostDataClass, ComponentIdentity, ComponentKpis, ComponentRole,
    ComponentRun, KpiEntry, KpiSource, OpexCostDataClass, Results,
};
use hisim_pv_system::PvSystemTwin;
use hisim_utsp_connector::UtspConnectorTwin;
use hisim_weather::WeatherTwin;

/// The object-safe view of one [`Component`] that the loop and the run's post-processing need; `Component` itself is
/// `Sized`, so its post-processing half comes from `hisim_postprocessing::ComponentKpis`.
pub trait TwinObject {
    /// One `i_simulate`, writing into the reused outputs.
    fn simulate(&mut self, step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal>;

    /// `i_save_state`.
    fn save_state(&mut self);

    /// `i_restore_state`.
    fn restore_state(&mut self);

    /// The sim repository entries the twin publishes once built (D20).
    fn published(&self) -> Vec<(String, serde_json::Value)>;

    /// `Component.component_kpi_entries`: the twin's entries over the finished run, stamped with its source.
    ///
    /// # Errors
    /// The component's own refusal.
    fn component_kpi_entries(&self, run: &ComponentRun<'_>, source: &KpiSource) -> Result<Vec<KpiEntry>, Refusal>;

    /// `Component.get_cost_opex`: the twin's operational costs over the finished run.
    ///
    /// # Errors
    /// The component's own refusal.
    fn cost_opex(&self, run: &ComponentRun<'_>) -> Result<OpexCostDataClass, Refusal>;

    /// `Component.capital_cost_data`: the twin type's capital costs from its own configuration.
    ///
    /// # Errors
    /// The component's own refusal; the static method may write rounded capex back into the configuration.
    fn capital_cost_data(
        &self,
        config: &mut Fields,
        parameters: &SimulationParameters,
    ) -> Result<CapexCostDataClass, Refusal>;
}

impl<T: Component + ComponentKpis + 'static> TwinObject for T {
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

    fn component_kpi_entries(&self, run: &ComponentRun<'_>, source: &KpiSource) -> Result<Vec<KpiEntry>, Refusal> {
        component_kpi_entries(self, run, source)
    }

    fn cost_opex(&self, run: &ComponentRun<'_>) -> Result<OpexCostDataClass, Refusal> {
        ComponentKpis::get_cost_opex(self, run)
    }

    fn capital_cost_data(
        &self,
        config: &mut Fields,
        parameters: &SimulationParameters,
    ) -> Result<CapexCostDataClass, Refusal> {
        capital_cost_data::<T>(config, parameters)
    }
}

/// The post-processing of one registered class: the three methods of `ComponentKpis` dispatched to the twin object.
///
/// A registered class whose Python post-processing is not ported has no code here, so a run without Python refuses it
/// rather than answering with a component rebuilt from its hand-over.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PostprocessingCode;

impl PostprocessingCode {
    /// The dispatch of a class whose three post-processing methods are ported.
    #[must_use]
    pub const fn new() -> Self {
        Self
    }

    /// `Component.component_kpi_entries` of one twin over the finished run.
    ///
    /// # Errors
    /// The component's own refusal.
    pub fn component_kpi_entries(
        &self,
        twin: &dyn TwinObject,
        run: &ComponentRun<'_>,
        source: &KpiSource,
    ) -> Result<Vec<KpiEntry>, Refusal> {
        twin.component_kpi_entries(run, source)
    }

    /// `Component.get_cost_opex` of one twin over the finished run.
    ///
    /// # Errors
    /// The component's own refusal.
    pub fn cost_opex(&self, twin: &dyn TwinObject, run: &ComponentRun<'_>) -> Result<OpexCostDataClass, Refusal> {
        twin.cost_opex(run)
    }

    /// `Component.capital_cost_data` of one twin's type, with the component's own mutable configuration.
    ///
    /// # Errors
    /// The component's own refusal.
    pub fn capital_cost_data(
        &self,
        twin: &dyn TwinObject,
        config: &mut Fields,
        parameters: &SimulationParameters,
    ) -> Result<CapexCostDataClass, Refusal> {
        twin.capital_cost_data(config, parameters)
    }
}

impl Default for PostprocessingCode {
    /// A ported class's dispatch, the default of a registry entry that declares its post-processing.
    fn default() -> Self {
        Self::new()
    }
}

/// A constructor of an erased twin from the hand-over Python wrote for it.
type TwinConstructor = fn(&Handover) -> Result<Box<dyn TwinObject>, Refusal>;

/// `Component::declare` of a twin type: its ports from its realized configuration and the run's parameters.
type TwinDeclare = fn(&Fields, &SimulationParameters) -> Result<Declaration, Refusal>;

/// One registered twin: what `hisim.rust_engine.twins.TWINS` says of it, and its constructor, declaration and
/// post-processing dispatch.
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
    /// The class's role in the opex and capex tables; every other registered class is `Other`.
    pub cost_role: ComponentRole,
    /// `ComponentKpis` of the class, or `None` where its Python post-processing is not ported.
    postprocessing: Option<PostprocessingCode>,
    /// The twin's constructor from its hand-over.
    construct: TwinConstructor,
    /// The twin's `Component::declare`.
    declare: TwinDeclare,
}

impl TwinSpec {
    /// One twin of type `T` under its Python name and class, publishing and reading no repository entry.
    fn of<T: Component + ComponentKpis + 'static>(name: &'static str, class_path: &'static str) -> Self {
        Self {
            name,
            class_path,
            publishes: &[],
            reads: &[],
            dynamic: false,
            cost_role: ComponentRole::Other,
            postprocessing: None,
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

    /// The same twin, whose three post-processing methods are ported to Rust.
    const fn with_postprocessing(mut self) -> Self {
        self.postprocessing = Some(PostprocessingCode::new());
        self
    }

    /// The same twin under the role the two cost tables give its class.
    const fn cost_role(mut self, role: ComponentRole) -> Self {
        self.cost_role = role;
        self
    }

    /// The class's post-processing dispatch.
    ///
    /// # Errors
    /// A `NotImplementedError` refusal naming the class whose post-processing no Rust component carries yet.
    pub fn postprocessing_code(&self) -> Result<PostprocessingCode, Refusal> {
        self.postprocessing.ok_or_else(|| {
            Refusal::new(
                "NotImplementedError",
                format!(
                    "the post-processing of {} ({}) is not ported to Rust: a run without Python cannot report its \
                     KPIs and costs.",
                    self.class_path, self.name
                ),
            )
        })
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
            TwinSpec::of::<BatteryTwin>("battery", "hisim.components.advanced_battery_bslib.Battery")
                .with_postprocessing(),
            TwinSpec::of::<BuildingTwin>("building", "hisim.components.building.building.Building")
                .dynamic()
                .reading(&[WEATHER_SERIES_ARTIFACT_KEY])
                .with_postprocessing(),
            TwinSpec::of::<DhwStorageTwin>("dhw_storage", "hisim.components.simple_water_storage.SimpleDHWStorage")
                .with_postprocessing(),
            TwinSpec::of::<ElectricityMeterTwin>(
                "electricity_meter",
                "hisim.components.electricity_meter.ElectricityMeter",
            )
            .dynamic()
            .cost_role(ComponentRole::Meter)
            .with_postprocessing(),
            TwinSpec::of::<EmsTwin>(
                "ems",
                "hisim.components.controller_l2_energy_management_system.L2GenericEnergyManagementSystem",
            )
            .dynamic()
            .cost_role(ComponentRole::Meter)
            .with_postprocessing(),
            TwinSpec::of::<HeatDistributionTwin>(
                "heat_distribution",
                "hisim.components.heat_distribution_system.HeatDistribution",
            )
            .with_postprocessing(),
            TwinSpec::of::<HeatDistributionControllerTwin>(
                "heat_distribution_controller",
                "hisim.components.heat_distribution_system.HeatDistributionController",
            )
            .with_postprocessing(),
            TwinSpec::of::<HeatPumpTwin>(
                "heat_pump",
                "hisim.components.more_advanced_heat_pump.heat_pump.MoreAdvancedHeatPumpHPLib",
            )
            .cost_role(ComponentRole::HeatPump)
            .with_postprocessing(),
            TwinSpec::of::<HeatPumpControllerDhwTwin>(
                "heat_pump_controller_dhw",
                "hisim.components.more_advanced_heat_pump.controller_dhw.MoreAdvancedHeatPumpHPLibControllerDHW",
            )
            .with_postprocessing(),
            TwinSpec::of::<HeatPumpControllerShTwin>(
                "heat_pump_controller_sh",
                "hisim.components.more_advanced_heat_pump.controller_space_heating.MoreAdvancedHeatPumpHPLibControllerSpaceHeating",
            )
            .with_postprocessing(),
            TwinSpec::of::<HeatingCurveTwin>("heating_curve", "hisim.components.heating_curve.HeatingCurveController")
                .with_postprocessing(),
            TwinSpec::of::<HotWaterStorageTwin>(
                "hot_water_storage",
                "hisim.components.simple_water_storage.SimpleHotWaterStorage",
            )
            .with_postprocessing(),
            TwinSpec::of::<PvSystemTwin>("pv_system", "hisim.components.generic_pv_system.PVSystem")
                .reading(&[WEATHER_SERIES_ARTIFACT_KEY])
                .with_postprocessing(),
            TwinSpec::of::<UtspConnectorTwin>(
                "utsp_connector",
                "hisim.components.loadprofilegenerator_utsp_connector.UtspLpgConnector",
            )
            .with_postprocessing(),
            TwinSpec::of::<WeatherTwin>("weather", "hisim.components.weather.Weather")
                .publishing(&[WEATHER_SERIES_ARTIFACT_KEY])
                .with_postprocessing(),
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

    /// One registered twin's whole specification, by its name.
    ///
    /// # Errors
    /// A `ValueError` refusal naming the unregistered twin and the names the registry holds.
    pub fn spec(&self, name: &str) -> Result<TwinSpec, Refusal> {
        self.twins.get(name).copied().ok_or_else(|| {
            Refusal::value_error(format!(
                "The native twin {name} is not registered; registered: {:?}.",
                self.names().collect::<Vec<_>>()
            ))
        })
    }

    /// Build a twin from its registered name and hand-over.
    ///
    /// # Errors
    /// A `ValueError` refusal if the name is not registered, or the twin's own first refusal from the hand-over.
    pub(crate) fn construct(&self, name: &str, handover: &Handover) -> Result<Box<dyn TwinObject>, Refusal> {
        let spec = self.spec(name)?;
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
fn construct<T: Component + ComponentKpis + 'static>(handover: &Handover) -> Result<Box<dyn TwinObject>, Refusal> {
    Ok(Box::new(T::from_handover(handover)?))
}

/// One component the loop runs natively, with the buffers of one call reused from pass to pass and the configuration,
/// parameters and identity its post-processing reads after the run.
///
/// The engine hands these objects back after a run, so a component's KPIs see the state its last step left and the
/// configuration its opex and capex methods wrote, not a twin rebuilt from its hand-over.
pub struct NativeComponent {
    /// The concrete twin, behind its object-safe view.
    twin: Box<dyn TwinObject>,
    /// The registered class's name, role and post-processing dispatch.
    spec: TwinSpec,
    /// `component_id.building_label` and `kpi_source()` of the component.
    identity: ComponentIdentity,
    /// `self.config`: one mutable object, as Python's configuration is; capex writes its rounded values back.
    config: RefCell<Fields>,
    /// `self.my_simulation_parameters` of a whole component's hand-over.
    parameters: SimulationParameters,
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
    /// Build a native component from its registered specification, erased twin, whole hand-over and the plan's slots.
    ///
    /// # Errors
    /// A `ValueError` refusal if the hand-over carries no simulation parameters, or its configuration has no readable
    /// component identity.
    pub(crate) fn new(
        spec: TwinSpec,
        twin: Box<dyn TwinObject>,
        handover: &Handover,
        input_sources: Vec<Option<usize>>,
        output_slots: Vec<usize>,
    ) -> Result<Self, Refusal> {
        Ok(Self {
            twin,
            spec,
            identity: ComponentIdentity::from_configuration(&handover.config, &handover.component_name)?,
            config: RefCell::new(handover.config.clone()),
            parameters: handover.parameters()?.clone(),
            outputs: Outputs::new(handover.output_names.len()),
            inputs: vec![0.0; input_sources.len()],
            input_sources,
            output_slots,
        })
    }

    /// `self.component_name`.
    #[must_use]
    pub fn component_name(&self) -> &str {
        &self.identity.source.name
    }

    /// `self.component_id.building_label`.
    #[must_use]
    pub fn building_label(&self) -> &str {
        &self.identity.building_label
    }

    /// The mirrored Python class, `module.ClassName`.
    #[must_use]
    pub fn class_path(&self) -> &'static str {
        self.spec.class_path
    }

    /// The class's role in the two cost tables.
    #[must_use]
    pub fn cost_role(&self) -> ComponentRole {
        self.spec.cost_role
    }

    /// `self.kpi_source()`.
    #[must_use]
    pub fn source(&self) -> &KpiSource {
        &self.identity.source
    }

    /// The run as this component's post-processing methods read it.
    #[must_use]
    fn run_of<'a>(&'a self, results: &'a Results) -> ComponentRun<'a> {
        ComponentRun::new(self.component_name(), &self.config, &self.parameters, results)
    }

    /// The class's post-processing dispatch, refusing one whose Python post-processing is not ported.
    ///
    /// # Errors
    /// A `NotImplementedError` refusal naming the class.
    fn postprocessing_code(&self) -> Result<PostprocessingCode, Refusal> {
        self.spec.postprocessing_code()
    }

    /// Refuse the run before any KPI or cost is computed when a class's post-processing is not ported.
    ///
    /// # Errors
    /// A `NotImplementedError` refusal naming the class.
    pub fn ensure_postprocessing_is_ported(&self) -> Result<(), Refusal> {
        self.postprocessing_code().map(|_| ())
    }

    /// `Component.component_kpi_entries` of the component after the run, stamped with its own source.
    ///
    /// # Errors
    /// The class's or the component's own refusal.
    pub fn component_kpi_entries(&self, results: &Results) -> Result<Vec<KpiEntry>, Refusal> {
        let code = self.postprocessing_code()?;
        code.component_kpi_entries(self.twin.as_ref(), &self.run_of(results), self.source())
    }

    /// `Component.get_cost_opex` of the component after the run.
    ///
    /// # Errors
    /// The class's or the component's own refusal; capex may write rounded values into the configuration.
    pub fn cost_opex(&self, results: &Results) -> Result<OpexCostDataClass, Refusal> {
        let code = self.postprocessing_code()?;
        code.cost_opex(self.twin.as_ref(), &self.run_of(results))
    }

    /// `Component.capital_cost_data` of the component after the run.
    ///
    /// # Errors
    /// The class's or the component's own refusal; the static capex may write rounded values into the configuration.
    pub fn capital_cost_data(&self) -> Result<CapexCostDataClass, Refusal> {
        let code = self.postprocessing_code()?;
        let mut config = self.config.borrow_mut();
        code.capital_cost_data(self.twin.as_ref(), &mut config, &self.parameters)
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

#[cfg(test)]
mod tests {
    use super::*;
    use hisim_component::StateValue;
    use hisim_postprocessing::{KpiTagEnumClass, KpiValue};
    use serde_json::json;

    /// A twin whose KPI reports a state value changed by every step, so a rebuilt component would answer differently.
    struct StateTwin {
        /// The state the last converged step left.
        state: f64,
        /// The state saved at the start of a time step.
        saved: f64,
    }

    impl Component for StateTwin {
        fn from_handover(_handover: &Handover) -> Result<Self, Refusal> {
            Ok(Self { state: 0.0, saved: 0.0 })
        }

        fn simulate(&mut self, _step: Step, _inputs: &[f64], _outputs: &mut Outputs) -> Result<(), Refusal> {
            self.state += 1.0;
            Ok(())
        }

        fn save_state(&mut self) {
            self.saved = self.state;
        }

        fn restore_state(&mut self) {
            self.state = self.saved;
        }

        fn get_state(&self) -> Vec<(String, StateValue)> {
            vec![(String::from("state"), StateValue::Float(self.state))]
        }

        fn set_state(&mut self, _path: &str, _value: &StateValue) -> Result<(), Refusal> {
            Ok(())
        }
    }

    impl ComponentKpis for StateTwin {
        const MODELS_NO_DEVICE: bool = true;

        fn get_component_kpi_entries(&self, _run: &ComponentRun<'_>) -> Result<Vec<KpiEntry>, Refusal> {
            Ok(vec![KpiEntry::derived("Last state", "-", Some(KpiValue::Number(self.state)), KpiTagEnumClass::General)])
        }
    }

    /// A whole hand-over with an identity and run parameters, as a pure Rust run writes it.
    fn handover() -> Handover {
        let text = json!({
            "twin": "state", "class": "Example.State", "component_name": "state",
            "config_class": "Example.StateConfig",
            "config": {"component_id": {"name": "state", "building": null, "unit": null}},
            "seconds_per_timestep": 900, "input_names": ["Input"], "connected_inputs": [false],
            "output_names": ["Output"],
            "simulation_parameters": {
                "start_date": "2021-01-01T00:00:00", "end_date": "2021-01-02T00:00:00",
                "seconds_per_timestep": 900, "year": 2021, "timesteps": 96, "country": "DE",
                "weather_year": null, "part_load_above_seconds": 600.0, "surplus_control": true,
                "multiple_buildings": false
            },
            "attributes": {}, "state_paths": [], "state_types": {}
        })
        .to_string();
        Handover::parse(&text).expect("a whole hand-over")
    }

    /// A component's KPIs are computed from the twin the loop stepped, not from a twin rebuilt from its hand-over:
    /// after three steps its state KPI is three and its source is the component's own identity.
    #[test]
    fn a_component_s_kpis_see_the_run_s_last_state() {
        let handover = handover();
        let spec = TwinSpec::of::<StateTwin>("state", "Example.State").with_postprocessing();
        let twin: Box<dyn TwinObject> = Box::new(StateTwin::from_handover(&handover).expect("a twin"));
        let mut native = NativeComponent::new(spec, twin, &handover, vec![None], vec![0]).expect("a native component");
        for _ in 0..3 {
            native.save_state();
            native.call(Step { timestep: 0, force_convergence: false }, &mut [0.0]).expect("a step");
        }
        let results = Results::new(Vec::new(), Vec::new(), 900).expect("empty results");
        let entries = native.component_kpi_entries(&results).expect("the component's KPIs");
        assert_eq!(entries.len(), 1);
        assert_eq!(entries[0].value, Some(KpiValue::Number(3.0)));
        assert_eq!(entries[0].source, Some(native.source().clone()));
    }

    /// A registered class without post-processing code is refused with Python's class and its dotted class path.
    #[test]
    fn an_unported_class_s_postprocessing_is_refused() {
        let handover = handover();
        let spec = TwinSpec::of::<StateTwin>("state", "Example.State");
        let twin: Box<dyn TwinObject> = Box::new(StateTwin::from_handover(&handover).expect("a twin"));
        let native = NativeComponent::new(spec, twin, &handover, vec![None], vec![0]).expect("a native component");
        let refusal = native.ensure_postprocessing_is_ported().expect_err("no post-processing code");
        assert_eq!(refusal.class_name, "NotImplementedError");
        assert!(refusal.message.contains("Example.State"), "{}", refusal.message);
    }
}
