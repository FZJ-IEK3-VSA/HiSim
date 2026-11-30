//! `GenericBoilerController`'s ports, by the Python attribute names of `__init__` (without the `_channel` suffix),
//! bound to their positions in the hand-over once.
//!
//! The controller always declares the part-load inputs and outputs, whether a store feeds them or not. Whether an
//! input is *connected* is separate: an unconnected one reads 0.0, and
//! [`crate::part_load::StartOfStepPartLoadControl::store_is_wired`] branches on the buffer's two end-temperature
//! inputs. The hot-water tank's start temperature is the one port the configuration declares only sometimes. The
//! part-load controls' ports are separate groups, as Python's `PartLoadControl` and `StartOfStepPartLoadControl`
//! own those channels themselves.

hisim_component::input_ports! {
    /// The inputs `GenericBoilerController.__init__` declares itself.
    pub struct ControllerInputs {
        /// `WaterTemperatureInputFromWaterStorage`, the buffer's start-of-step temperature, in °C.
        water_temperature_space_heating_input: required "WaterTemperatureInputFromWaterStorage",
        /// `WaterTemperatureInputFromDHWStorage`, the tank's start-of-step temperature, only with hot water, in °C.
        water_temperature_dhw_input: optional "WaterTemperatureInputFromDHWStorage",
        /// `SpaceHeatingSupplyTemperatureSetInCelsius`, the heating curve's flow temperature, in °C.
        supply_temperature_set: required "SpaceHeatingSupplyTemperatureSetInCelsius",
        /// `HeatingSeason`, 1 in the heating season and 0 outside it.
        heating_season: required "HeatingSeason",
    }
}

hisim_component::input_ports! {
    /// The two inputs `PartLoadControl.__init__` adds for the hot-water charge.
    pub struct DhwPartLoadInputs {
        /// `WaterTemperatureAtEndOfStepFromDHWStorageInCelsius`, the tank's end temperature, in °C.
        end_temperature: required "WaterTemperatureAtEndOfStepFromDHWStorageInCelsius",
        /// `ActualPartLoadRatioDhw`, the fraction of the step the boiler reports it charged hot water.
        actual_ratio: required "ActualPartLoadRatioDhw",
    }
}

hisim_component::input_ports! {
    /// The three inputs `StartOfStepPartLoadControl.__init__` adds for the space-heating charge.
    pub struct SpaceHeatingPartLoadInputs {
        /// `WaterTemperatureAtEndOfStepFromWaterStorageInCelsius`, the buffer's end temperature, in °C.
        end_temperature: required "WaterTemperatureAtEndOfStepFromWaterStorageInCelsius",
        /// `WaterTemperatureAtEndOfStepWithoutBoilerFromWaterStorageInCelsius`, the buffer's end without the boiler,
        /// in °C.
        end_temperature_without_circuit: required "WaterTemperatureAtEndOfStepWithoutBoilerFromWaterStorageInCelsius",
        /// `ActualPartLoadRatioSh`, the fraction of the step the boiler reports it charged the buffer.
        actual_ratio: required "ActualPartLoadRatioSh",
    }
}

hisim_component::output_ports! {
    /// The outputs `GenericBoilerController.__init__` declares itself.
    pub struct ControllerOutputs {
        /// `ControlSignalToGenericBoiler`, the fraction of the boiler's maximal thermal power.
        control_signal_to_generic_boiler: required "ControlSignalToGenericBoiler",
        /// `OperatingMode`, the operating mode's number: 0 off, 1 space heating, 2 hot water.
        operating_mode: required "OperatingMode",
        /// `TemperatureDelta`, the lift the boiler is asked for, in K.
        temperature_delta: required "TemperatureDelta",
        /// `ControlSignalForSpaceHeatingRemainder`, the control signal for the rest of a hot-water step.
        control_signal_for_space_heating_remainder: required "ControlSignalForSpaceHeatingRemainder",
        /// `TemperatureDeltaForSpaceHeatingRemainderInKelvin`, the lift of that remainder charge, in K.
        temperature_delta_for_space_heating_remainder: required "TemperatureDeltaForSpaceHeatingRemainderInKelvin",
        /// `SupplyTemperatureSetForDHWInCelsius`, the warm-water aim plus the hysteresis, in °C.
        supply_temperature_set_for_dhw_in_celsius: required "SupplyTemperatureSetForDHWInCelsius",
    }
}

hisim_component::output_ports! {
    /// The two outputs `PartLoadControl.__init__` adds for the hot-water charge.
    pub struct DhwPartLoadOutputs {
        /// `RequestedPartLoadRatioDhw`, the fraction of the step the boiler is to charge hot water.
        requested_ratio: required "RequestedPartLoadRatioDhw",
        /// `TargetTemperatureDhwInCelsius`, the warm-water aim the charge ends at, in °C.
        target: required "TargetTemperatureDhwInCelsius",
    }
}

hisim_component::output_ports! {
    /// The two outputs `StartOfStepPartLoadControl.__init__` adds for the space-heating charge.
    pub struct SpaceHeatingPartLoadOutputs {
        /// `RequestedPartLoadRatioSh`, the fraction of the step the boiler is to charge the buffer.
        requested_ratio: required "RequestedPartLoadRatioSh",
        /// `TargetTemperatureShInCelsius`; declared because this controller always passes `target_output_name`, and
        /// `publish` still checks the channel as Python does.
        target: optional "TargetTemperatureShInCelsius",
    }
}
