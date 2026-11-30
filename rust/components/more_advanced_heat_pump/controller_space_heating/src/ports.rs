//! The space-heating controller's ports, by the Python attribute names of `__init__` (without the `_channel`
//! suffix), bound to their positions in the hand-over once.
//!
//! The controller declares every input and output here in every configuration. Whether an input is *connected* to a
//! source is separate: an unconnected one reads 0.0, and `StartOfStepPartLoadControl.store_is_wired` branches on
//! the two end-temperature inputs' `connected_inputs`. The part-load control's own ports are a separate group, as
//! Python's `StartOfStepPartLoadControl` owns those channels itself.

hisim_component::input_ports! {
    /// The inputs `MoreAdvancedHeatPumpHPLibControllerSpaceHeating.__init__` declares itself.
    pub struct ControllerInputs {
        /// `WaterTemperatureInput`, the buffer's start-of-step temperature, in °C.
        water_temperature_input: required "WaterTemperatureInput",
        /// `SpaceHeatingSupplyTemperatureSetInCelsius`, the heating curve's flow temperature, in °C.
        supply_temperature_set: required "SpaceHeatingSupplyTemperatureSetInCelsius",
        /// `HeatingSeason`, 1 in the heating season and 0 outside it.
        heating_season: required "HeatingSeason",
        /// `DailyAverageOutsideTemperature`, for control mode 2's cooling condition, in °C.
        daily_avg_outside_temperature_input: required "DailyAverageOutsideTemperature",
        /// `SimpleHotWaterStorageTemperatureModifier`, the energy manager's raise, in K.
        simple_hot_water_storage_temperature_modifier: required "SimpleHotWaterStorageTemperatureModifier",
        /// `ElectricalPowerTargetFromEnergyManagerInWatt`, the PV-mode target, in W.
        electrical_power_target_from_energy_manager_in_watt: required "ElectricalPowerTargetFromEnergyManagerInWatt",
        /// `ElectricalPowerAtFullLoadSpaceHeatingInWatt`, the compressor's full-load draw, in W.
        electrical_power_at_full_load_space_heating_in_watt: required "ElectricalPowerAtFullLoadSpaceHeatingInWatt",
    }
}

hisim_component::input_ports! {
    /// The three inputs `StartOfStepPartLoadControl.__init__` adds to the controller.
    pub struct PartLoadInputs {
        /// `WaterTemperatureAtEndOfStepFromWaterStorageInCelsius`, the buffer's end temperature, in °C.
        end_temperature: required "WaterTemperatureAtEndOfStepFromWaterStorageInCelsius",
        /// `WaterTemperatureAtEndOfStepWithoutHeatPumpFromWaterStorageInCelsius`, in °C.
        end_temperature_without_circuit: required "WaterTemperatureAtEndOfStepWithoutHeatPumpFromWaterStorageInCelsius",
        /// `ActualPartLoadRatioSh`, the fraction of the step the heat pump reports it ran.
        actual_ratio: required "ActualPartLoadRatioSh",
    }
}

hisim_component::output_ports! {
    /// The outputs `MoreAdvancedHeatPumpHPLibControllerSpaceHeating.__init__` declares itself.
    pub struct ControllerOutputs {
        /// `State_SH`, the mode as -1, 0 or 1.
        state: required "State_SH",
        /// `OwnNeedElectricalPowerInWatt`, the electricity of the unraised decision, in W.
        own_need_electrical_power_in_watt: required "OwnNeedElectricalPowerInWatt",
    }
}

hisim_component::output_ports! {
    /// The outputs `StartOfStepPartLoadControl.__init__` adds to the controller.
    pub struct PartLoadOutputs {
        /// `RequestedPartLoadRatioSh`, the fraction of the step the charge is to run.
        requested_ratio: required "RequestedPartLoadRatioSh",
        /// `TargetTemperatureShInCelsius`; declared because this controller always passes `target_output_name`, and
        /// `publish` still checks the channel as Python does.
        target: optional "TargetTemperatureShInCelsius",
    }
}
