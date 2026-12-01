//! `hisim/components/solar_thermal_system.py`: the solar thermal system's controller as a whole component.
//!
//! `SolarThermalSystemControllerConfig` is realized: it holds only `component_id`, and every number the controller
//! uses is a `ClassVar` of `SolarThermalSystemController`. The reader has already decoded and validated the identity,
//! so `__init__` derives no number from the configuration. In its order it declares the two temperature inputs, builds
//! the [`PartLoadControl`](crate::part_load::PartLoadControl) (whose `runs_part_load` follows from the run's simulation
//! parameters), declares the pump's control signal and sets the state in both references. `i_prepare_simulation` is
//! `pass`.
//!
//! One pass of `i_simulate` reads the tank's start-of-step temperature, asks `full_storage_stop_holds` about the two
//! edges of that hysteresis band, and then either republishes what the collector reported in a forced pass or decides
//! the pump with `pump_runs` and publishes its signal, target and requested ratio in an unforced one. It writes the
//! state of the pass and reads only the saved state, so a restore before a pass cannot change a decision.

use hisim_component::{
    Component, Fields, Handover, Memento, Outputs, Refusal, SimulationParameters, StateRecord, StateValue, Step,
};

use crate::part_load::{NextRequestedRatio, PartLoadControl};
use crate::ports::{input_value, ControllerInputs, ControllerOutputs};

/// `SWITCH_ON_TEMPERATURE_DIFFERENCE_IN_KELVIN`: how far the collector's sensor must read above the tank for a pump
/// that stood in the previous step to switch on, in K.
pub const SWITCH_ON_TEMPERATURE_DIFFERENCE_IN_KELVIN: f64 = 7.0;
/// `SWITCH_OFF_TEMPERATURE_DIFFERENCE_IN_KELVIN`: how far it must read above the tank for a pump that ran to keep
/// running, in K.
pub const SWITCH_OFF_TEMPERATURE_DIFFERENCE_IN_KELVIN: f64 = 3.0;
/// `MAXIMUM_STORAGE_TEMPERATURE_IN_CELSIUS`: the tank temperature above which the pump stops, in °C.
pub const MAXIMUM_STORAGE_TEMPERATURE_IN_CELSIUS: f64 = 80.0;
/// `FULL_STORAGE_RESTART_BELOW_MAXIMUM_IN_KELVIN`: how far below the maximum the tank must start a step before a
/// pump the full storage stopped runs again, in K.
pub const FULL_STORAGE_RESTART_BELOW_MAXIMUM_IN_KELVIN: f64 = 3.0;

/// `ControlSignalToSolarThermalSystem` while the pump runs: Python's `1`, written as a float by `set_output_value`.
const PUMP_ON: f64 = 1.0;
/// `ControlSignalToSolarThermalSystem` while the pump stands: Python's `0`, written as a float.
const PUMP_OFF: f64 = 0.0;

/// `SolarThermalSystemControllerConfig`: the realized configuration, which holds the component's identity alone.
///
/// `component_id` belongs to the identity the reader has already decoded and checked; the component neither reads nor
/// re-checks it, and no field of it reaches the step. The generic checks of the reader (the identity's names, a field
/// left unresolved, the simulation window) stay with the reader too.
#[derive(Debug, Clone)]
pub struct SolarThermalSystemControllerConfig {
    /// `self.config`: the realized configuration as handed over, kept as Python's `__init__` keeps it.
    pub realized: Fields,
}

impl SolarThermalSystemControllerConfig {
    /// `__init__`'s `self.config = config`: hold the realized configuration, without reading a field of it.
    pub fn from_handover(handover: &Handover) -> Self {
        Self { realized: handover.config.clone() }
    }
}

hisim_component::state_record! {
    /// `SolarThermalSystemControllerState`: the frozen state dataclass Python holds under `state` and
    /// `previous_state`. Its two fields are Python `bool`s, in the dataclass's order.
    pub struct SolarThermalSystemControllerState {
        /// Whether the pump runs: signalled on with a part-load ratio above 0.
        pump_runs: bool,
        /// Whether the full-storage stop holds the pump.
        full_storage_stop_holds: bool,
    }
}

impl SolarThermalSystemControllerState {
    /// `SolarThermalSystemControllerState(pump_runs=False, full_storage_stop_holds=False)`: the state of both
    /// references after `__init__`.
    pub fn initial() -> Self {
        Self { pump_runs: false, full_storage_stop_holds: false }
    }
}

/// The keyword-only values of `full_storage_stop_holds`.
#[derive(Debug, Clone, Copy)]
pub struct FullStorageStop {
    /// The tank's temperature at the step's start, in °C.
    pub storage_temperature_at_start_in_celsius: f64,
    /// Whether the stop held in the previous step, the controller's saved state.
    pub stop_held_in_previous_step: bool,
}

/// The keyword-only values of `pump_runs`, the temperatures in °C.
#[derive(Debug, Clone, Copy)]
pub struct PumpRuns {
    /// The collector's sensor temperature at the step's start, in °C.
    pub collector_sensor_temperature_in_celsius: f64,
    /// The tank's temperature at the step's start, in °C.
    pub storage_temperature_at_start_in_celsius: f64,
    /// Whether the full-storage stop holds the pump in this pass.
    pub full_storage_stop_holds: bool,
    /// Whether the pump ran in the previous step, the controller's saved state.
    pub pump_ran_in_previous_step: bool,
}

/// `SolarThermalSystemControllerTwin`: `hisim/components/solar_thermal_system.py`'s
/// `SolarThermalSystemController` as a whole Rust component.
///
/// Its whole memory is one state record held by two references, [`Memento`]: the state of the pass being iterated and
/// the state saved at the start of the timestep. The step reads only the saved one, so restoring before a pass changes
/// no output; a save copies the last pass's decision into it.
#[derive(Debug, Clone)]
pub struct SolarThermalSystemControllerTwin {
    /// `self.config`: the realized configuration.
    pub config: SolarThermalSystemControllerConfig,
    /// `self.my_simulation_parameters`: the run's parameters `__init__` holds.
    pub my_simulation_parameters: SimulationParameters,
    /// `self.storage_temperature_at_start_deg_c_input_channel` and `self.collector_sensor_temperature_input_channel`.
    pub inputs: ControllerInputs,
    /// `self.part_load`: the requested-ratio and target part of this L1 controller.
    pub part_load: PartLoadControl,
    /// `self.control_signal_to_solar_thermal_system_channel`.
    pub outputs: ControllerOutputs,
    /// `self.state` and `self.previous_state`: the state of the pass and the state saved at the timestep's start.
    pub state: Memento<SolarThermalSystemControllerState>,
}

impl SolarThermalSystemControllerTwin {
    /// `__init__`: hold the configuration and the run's parameters, bind the controller's own two inputs, build the
    /// part-load control, bind the controller's own output and set both state references to the initial state.
    ///
    /// # Errors
    /// A `ValueError` refusal for a hand-over without the run's parameters or a port the class declares.
    pub fn from_interface(handover: &Handover) -> Result<Self, Refusal> {
        let config = SolarThermalSystemControllerConfig::from_handover(handover);
        let my_simulation_parameters = handover.parameters()?.clone();
        let inputs = ControllerInputs::bind(handover)?;
        let part_load = PartLoadControl::from_handover(handover, &my_simulation_parameters)?;
        let outputs = ControllerOutputs::bind(handover)?;
        let state = Memento::from_initial_state(SolarThermalSystemControllerState::initial());
        Ok(Self { config, my_simulation_parameters, inputs, part_load, outputs, state })
    }

    /// `i_prepare_simulation`: Python's preparation is `pass`, so nothing follows the construction.
    pub fn i_prepare_simulation(&self) {}

    /// `full_storage_stop_holds`: return whether the full-storage stop holds the pump in this pass.
    ///
    /// The stop sets once the tank starts a step strictly above the 80 °C maximum and releases only once it starts a
    /// step at or below the maximum less 3 K, 77 °C. Between the edges it keeps the saved state. A NaN temperature
    /// fails both comparisons, so the stop does not hold, as Python's does.
    pub fn full_storage_stop_holds(request: &FullStorageStop) -> bool {
        let maximum_in_celsius = MAXIMUM_STORAGE_TEMPERATURE_IN_CELSIUS;
        if request.storage_temperature_at_start_in_celsius > maximum_in_celsius {
            return true;
        }
        let restart_temperature_in_celsius = maximum_in_celsius - FULL_STORAGE_RESTART_BELOW_MAXIMUM_IN_KELVIN;
        request.stop_held_in_previous_step
            && request.storage_temperature_at_start_in_celsius > restart_temperature_in_celsius
    }

    /// `pump_runs`: return whether the solar pump runs in a pass, from the two sensors, the stop and the saved state.
    ///
    /// A pump that ran keeps running while the sensor reads more than 3 K above the tank; one that stood switches on
    /// only strictly above 7 K. Either way the pump stands while the full-storage stop holds.
    pub fn pump_runs(request: &PumpRuns) -> bool {
        if request.full_storage_stop_holds {
            return false;
        }
        let least_difference_in_kelvin = if request.pump_ran_in_previous_step {
            SWITCH_OFF_TEMPERATURE_DIFFERENCE_IN_KELVIN
        } else {
            SWITCH_ON_TEMPERATURE_DIFFERENCE_IN_KELVIN
        };
        let difference_in_kelvin =
            request.collector_sensor_temperature_in_celsius - request.storage_temperature_at_start_in_celsius;
        difference_in_kelvin > least_difference_in_kelvin
    }

    /// `pump_ran_as_reported`: return whether the pump ran, from the actual ratio the collector reports.
    pub fn pump_ran_as_reported(actual_ratio: f64) -> bool {
        actual_ratio > 0.0
    }

    /// The forced branch of `i_simulate`: the signal follows the reported ratio, and above the threshold the
    /// requested-ratio port holds it. Python reads the actual ratio once for the signal and, above the threshold,
    /// once again in `publish_held`; both reads validate it. Returns whether the pump ran, for the state.
    ///
    /// # Errors
    /// A `ValueError` refusal where Python reads an actual ratio outside [0, 1].
    fn forced_pass(&self, inputs: &[f64], outputs: &mut Outputs) -> Result<bool, Refusal> {
        let pump_runs = Self::pump_ran_as_reported(self.part_load.actual_ratio(inputs)?);
        outputs.set(self.outputs.control_signal_to_solar_thermal_system, control_signal(pump_runs));
        self.part_load.publish_held(inputs, outputs)?;
        Ok(pump_runs)
    }

    /// The unforced branch of `i_simulate`: decide the pump from the saved state, publish the signal, the target and
    /// the requested ratio, and return whether the pump ran with a requested ratio above 0, for the state.
    ///
    /// # Errors
    /// A `ValueError` refusal where `PartLoadControl.publish` reads an actual ratio outside [0, 1].
    fn unforced_pass(
        &self,
        inputs: &[f64],
        outputs: &mut Outputs,
        storage_temperature_at_start_in_celsius: f64,
        full_storage_stop_holds: bool,
    ) -> Result<bool, Refusal> {
        let pump_runs = Self::pump_runs(&PumpRuns {
            collector_sensor_temperature_in_celsius: input_value(self.inputs.collector_sensor_temperature, inputs),
            storage_temperature_at_start_in_celsius,
            full_storage_stop_holds,
            pump_ran_in_previous_step: self.state.saved.pump_runs,
        });
        outputs.set(self.outputs.control_signal_to_solar_thermal_system, control_signal(pump_runs));
        let requested_ratio = self.part_load.publish(
            inputs,
            outputs,
            &NextRequestedRatio {
                device_runs: pump_runs,
                start_temperature_in_celsius: storage_temperature_at_start_in_celsius,
                target_temperature_in_celsius: MAXIMUM_STORAGE_TEMPERATURE_IN_CELSIUS,
            },
        )?;
        Ok(pump_runs && requested_ratio > 0.0)
    }
}

/// `1 if pump_runs else 0`, published as a float by Python's `stsv.set_output_value`.
fn control_signal(pump_runs: bool) -> f64 {
    if pump_runs {
        PUMP_ON
    } else {
        PUMP_OFF
    }
}

/// The post-processing methods, `Component`'s refusing defaults until the twin ports its class's own (bead
/// 4fhq.37.3).
impl hisim_postprocessing::ComponentKpis for SolarThermalSystemControllerTwin {}

impl Component for SolarThermalSystemControllerTwin {
    /// Build the whole component from its configuration, the run's parameters and its ports as wired, then prepare.
    ///
    /// # Errors
    /// A `ValueError` refusal for a missing value of that interface.
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let component = Self::from_interface(handover)?;
        component.i_prepare_simulation();
        Ok(component)
    }

    /// `i_simulate`: read the tank's start temperature, decide the full-storage stop, run the forced or the unforced
    /// branch and write the state of this pass. Both branches read only the state saved at the timestep's start.
    ///
    /// # Errors
    /// A `ValueError` refusal where Python reads an actual part-load ratio outside [0, 1].
    fn simulate(&mut self, step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        let storage_temperature_at_start_in_celsius = input_value(self.inputs.storage_temperature_at_start, inputs);
        let full_storage_stop_holds = Self::full_storage_stop_holds(&FullStorageStop {
            storage_temperature_at_start_in_celsius,
            stop_held_in_previous_step: self.state.saved.full_storage_stop_holds,
        });
        let pump_ran = if step.force_convergence {
            self.forced_pass(inputs, outputs)?
        } else {
            self.unforced_pass(inputs, outputs, storage_temperature_at_start_in_celsius, full_storage_stop_holds)?
        };
        self.state.current = SolarThermalSystemControllerState { pump_runs: pump_ran, full_storage_stop_holds };
        Ok(())
    }

    /// `i_save_state`: copy the state of the last pass into the saved one.
    fn save_state(&mut self) {
        self.state.save();
    }

    /// `i_restore_state`: copy the saved state back into the state of the pass, as Python does. No pass reads that
    /// reference before writing it, so no output depends on the restore.
    fn restore_state(&mut self) {
        self.state.restore();
    }

    /// Both state references under Python's dotted paths, each field in its Python kind.
    fn get_state(&self) -> Vec<(String, StateValue)> {
        let mut entries = Vec::with_capacity(2 * <SolarThermalSystemControllerState as StateRecord>::FIELDS.len());
        self.state.push_entries(&mut entries);
        entries
    }

    /// Set one snapshot path; a path the controller does not model is ignored, as the contract says.
    ///
    /// # Errors
    /// A `ValueError` refusal if the value does not fit the field's kind.
    fn set_state(&mut self, path: &str, value: &StateValue) -> Result<(), Refusal> {
        self.state.set(path, value)?;
        Ok(())
    }
}
