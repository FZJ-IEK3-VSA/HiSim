//! `SolarThermalSystemController`'s ports, by the Python attribute names of `__init__` (without the `_channel`
//! suffix), bound to their positions in the hand-over once.
//!
//! `SolarThermalSystemController.__init__` declares the storage's start-of-step temperature and the collector's sensor
//! itself, then `PartLoadControl.__init__` adds the storage's end-of-step temperature and the collector's actual ratio
//! as inputs and the requested ratio and target as outputs, and the controller declares the pump's control signal last.
//! The hand-over lists the ports in that order; the two groups are separate, as Python's two classes own those channels
//! themselves. Every input is declared for every configuration, but whether one is *connected* is separate: an
//! unwired input reads 0.0.

use hisim_component::InputPort;

/// `SingleTimeStepValues.get_input_value`: an input whose source output is `None` reads 0.0.
pub fn input_value(port: InputPort, inputs: &[f64]) -> f64 {
    if port.is_connected() {
        port.value(inputs)
    } else {
        0.0
    }
}

hisim_component::input_ports! {
    /// The two inputs `SolarThermalSystemController.__init__` declares itself.
    pub struct ControllerInputs {
        /// `StorageTemperatureAtStartOfStepInCelsius`, the tank's temperature at the step's start, in °C.
        storage_temperature_at_start: required "StorageTemperatureAtStartOfStepInCelsius",
        /// `CollectorSensorTemperatureAtStartOfStepInCelsius`, in °C.
        collector_sensor_temperature: required "CollectorSensorTemperatureAtStartOfStepInCelsius",
    }
}

hisim_component::input_ports! {
    /// The two inputs `PartLoadControl.__init__` adds for the solar pump's store.
    pub struct PartLoadInputs {
        /// `StorageTemperatureAtEndOfStepInCelsius`, the tank's end temperature, in °C.
        end_temperature: required "StorageTemperatureAtEndOfStepInCelsius",
        /// `ActualPartLoadRatio`, the fraction of the step the collector reports its pump ran.
        actual_ratio: required "ActualPartLoadRatio",
    }
}

hisim_component::output_ports! {
    /// The one output `SolarThermalSystemController.__init__` declares itself.
    pub struct ControllerOutputs {
        /// `ControlSignalToSolarThermalSystem`, 1 while the pump runs and 0 while it stands.
        control_signal_to_solar_thermal_system: required "ControlSignalToSolarThermalSystem",
    }
}

hisim_component::output_ports! {
    /// The two outputs `PartLoadControl.__init__` adds for the solar pump's store.
    pub struct PartLoadOutputs {
        /// `RequestedPartLoadRatio`, the fraction of the step the pump is to run.
        requested_ratio: required "RequestedPartLoadRatio",
        /// `TargetTemperatureInCelsius`, the tank temperature above which the pump stops, in °C.
        target: required "TargetTemperatureInCelsius",
    }
}
