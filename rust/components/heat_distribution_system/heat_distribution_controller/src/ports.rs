//! The heat distribution controller's ports, by the Python attribute names of `__init__` (without the `_channel`
//! suffix), bound to their positions in the hand-over once.
//!
//! The controller declares its three inputs itself; `StartOfStepPartLoadControl` adds the buffer's two end
//! temperatures and the actual ratio. Every port exists in every configuration. Whether an input is *connected* to
//! a source is separate: the three part-load inputs and the room temperature are optional connections, and
//! `StartOfStepPartLoadControl.store_is_wired` branches on the two end-temperature inputs' `connected_inputs`.

hisim_component::input_ports! {
    /// The inputs `HeatDistributionController.__init__` declares itself.
    pub struct ControllerInputs {
        /// `TheoreticalThermalBuildingDemand`, the building's theoretical heating demand, in W.
        theoretical_thermal_building_demand: required "TheoreticalThermalBuildingDemand",
        /// `HeatingSeason`, 1 in the heating season and 0 outside it.
        heating_season: required "HeatingSeason",
        /// `TemperatureIndoorAirAtStartOfStepInCelsius`, the floor the buffer may not end below, in °C.
        room_temperature_at_start_of_step: required "TemperatureIndoorAirAtStartOfStepInCelsius",
    }
}

hisim_component::input_ports! {
    /// The three inputs `StartOfStepPartLoadControl.__init__` adds to the controller.
    pub struct PartLoadInputs {
        /// `WaterTemperatureAtEndOfStepFromWaterStorageInCelsius`, the buffer's end temperature, in °C.
        end_temperature: required "WaterTemperatureAtEndOfStepFromWaterStorageInCelsius",
        /// `WaterTemperatureAtEndOfStepWithoutHeatDistributionFromWaterStorageInCelsius`, in °C.
        end_temperature_without_circuit: required "WaterTemperatureAtEndOfStepWithoutHeatDistributionFromWaterStorageInCelsius",
        /// `ActualPartLoadRatio`, the fraction of the step the distribution circuit reports it ran.
        actual_ratio: required "ActualPartLoadRatio",
    }
}

hisim_component::output_ports! {
    /// The output `HeatDistributionController.__init__` declares itself.
    pub struct ControllerOutputs {
        /// `State`, the valve as 1 heating, -1 cooling, 0 shut or heating out of season.
        state: required "State",
    }
}

hisim_component::output_ports! {
    /// The output `StartOfStepPartLoadControl.__init__` adds to the controller.
    pub struct PartLoadOutputs {
        /// `RequestedPartLoadRatio`, the fraction of the step the circuit is to run.
        requested_ratio: required "RequestedPartLoadRatio",
    }
}
