//! Native twins in the loop: an object-safe wrapper over `hisim_component::Component`, a registry and one component's calls.
//!
//! `hisim_component::Component` is deliberately `Sized`, so it cannot be held as a trait object. [`TwinObject`] erases a
//! concrete twin type behind only the methods the loop calls, and [`TwinRegistry`] maps a registered name to its
//! constructor from a hand-over. [`NativeComponent`] owns the twin and the buffers of one call, so a pass gathers
//! inputs and scatters outputs without allocating.

use std::collections::BTreeMap;

use hisim_battery::BatteryTwin;
use hisim_building::BuildingTwin;
use hisim_component::{Component, Handover, Outputs, Refusal, Step};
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
}

/// A constructor of an erased twin from the hand-over Python wrote for it.
type TwinConstructor = fn(&Handover) -> Result<Box<dyn TwinObject>, Refusal>;

/// The names of the twins the loop can construct natively, mapped to their constructors.
///
/// A registry is built per loop, not held in a static: it holds no state between simulations.
#[derive(Debug, Clone)]
pub struct TwinRegistry {
    /// The constructors, by registered name; a `BTreeMap` makes the reported names stable.
    constructors: BTreeMap<&'static str, TwinConstructor>,
}

impl TwinRegistry {
    /// The registry of every twin this loop runs natively, under the names `hisim.rust_engine.twins.TWINS` gives
    /// them: the weather, the occupancy, the heat pump and its two controllers, the heating curve, the heat
    /// distribution system and its controller, the building, the hot-water tank, the space-heating buffer, the energy manager, the
    /// electricity meter, the battery and the PV system.
    pub fn standard() -> Self {
        let mut constructors: BTreeMap<&'static str, TwinConstructor> = BTreeMap::new();
        constructors.insert("battery", construct::<BatteryTwin>);
        constructors.insert("building", construct::<BuildingTwin>);
        constructors.insert("dhw_storage", construct::<DhwStorageTwin>);
        constructors.insert("electricity_meter", construct::<ElectricityMeterTwin>);
        constructors.insert("ems", construct::<EmsTwin>);
        constructors.insert("heat_distribution", construct::<HeatDistributionTwin>);
        constructors.insert("heat_distribution_controller", construct::<HeatDistributionControllerTwin>);
        constructors.insert("heat_pump", construct::<HeatPumpTwin>);
        constructors.insert("heat_pump_controller_dhw", construct::<HeatPumpControllerDhwTwin>);
        constructors.insert("heat_pump_controller_sh", construct::<HeatPumpControllerShTwin>);
        constructors.insert("heating_curve", construct::<HeatingCurveTwin>);
        constructors.insert("hot_water_storage", construct::<HotWaterStorageTwin>);
        constructors.insert("pv_system", construct::<PvSystemTwin>);
        constructors.insert("utsp_connector", construct::<UtspConnectorTwin>);
        constructors.insert("weather", construct::<WeatherTwin>);
        Self { constructors }
    }

    /// The registered names, in alphabetical order.
    pub fn names(&self) -> impl Iterator<Item = &'static str> + '_ {
        self.constructors.keys().copied()
    }

    /// Whether a plan may name this twin.
    pub fn contains(&self, name: &str) -> bool {
        self.constructors.contains_key(name)
    }

    /// Build a twin from its registered name and hand-over.
    ///
    /// # Errors
    /// A `ValueError` refusal if the name is not registered, or the twin's own first refusal from the hand-over.
    pub(crate) fn construct(&self, name: &str, handover: &Handover) -> Result<Box<dyn TwinObject>, Refusal> {
        let constructor = self.constructors.get(name).ok_or_else(|| {
            Refusal::value_error(format!(
                "The native twin {name} is not registered; registered: {:?}.",
                self.names().collect::<Vec<_>>()
            ))
        })?;
        constructor(handover)
    }
}

impl Default for TwinRegistry {
    /// The standard registry, so a caller can use `TwinRegistry::default()`.
    fn default() -> Self {
        Self::standard()
    }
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
