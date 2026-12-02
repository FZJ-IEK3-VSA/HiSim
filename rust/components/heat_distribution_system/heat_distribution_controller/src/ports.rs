//! The heat distribution controller's ports, by the Python attribute names of `__init__` (without the `_channel`
//! suffix), bound to their positions in the hand-over once.
//!
//! The controller declares its three inputs itself; `StartOfStepPartLoadControl` adds the buffer's two end
//! temperatures and the actual ratio. Every port exists in every configuration. Whether an input is *connected* to
//! a source is separate: the three part-load inputs and the room temperature are optional connections, and
//! `StartOfStepPartLoadControl.store_is_wired` branches on the two end-temperature inputs' `connected_inputs`.
//!
//! Each `=> CONSTANT` is the one spelling of a port's Python field name; the step binds it and
//! [`crate::declaration`] declares it under the same constant.

hisim_component::input_ports! {
    /// The inputs `HeatDistributionController.__init__` declares itself.
    pub struct ControllerInputs {
        /// `TheoreticalThermalBuildingDemand`, the building's theoretical heating demand, in W.
        theoretical_thermal_building_demand: required "TheoreticalThermalBuildingDemand" =>
            THEORETICAL_THERMAL_BUILDING_DEMAND,
        /// `HeatingSeason`, 1 in the heating season and 0 outside it.
        heating_season: required "HeatingSeason" => HEATING_SEASON,
        /// `TemperatureIndoorAirAtStartOfStepInCelsius`, the floor the buffer may not end below, in °C.
        room_temperature_at_start_of_step: required "TemperatureIndoorAirAtStartOfStepInCelsius" =>
            TEMPERATURE_INDOOR_AIR_AT_START_OF_STEP_IN_CELSIUS,
    }
}

hisim_component::input_ports! {
    /// The three inputs `StartOfStepPartLoadControl.__init__` adds to the controller.
    pub struct PartLoadInputs {
        /// `WaterTemperatureAtEndOfStepFromWaterStorageInCelsius`, the buffer's end temperature, in °C.
        end_temperature: required "WaterTemperatureAtEndOfStepFromWaterStorageInCelsius" =>
            WATER_TEMPERATURE_AT_END_OF_STEP_FROM_WATER_STORAGE_IN_CELSIUS,
        /// `WaterTemperatureAtEndOfStepWithoutHeatDistributionFromWaterStorageInCelsius`, in °C.
        end_temperature_without_circuit: required
            "WaterTemperatureAtEndOfStepWithoutHeatDistributionFromWaterStorageInCelsius" =>
            WATER_TEMPERATURE_AT_END_OF_STEP_WITHOUT_HEAT_DISTRIBUTION_FROM_WATER_STORAGE_IN_CELSIUS,
        /// `ActualPartLoadRatio`, the fraction of the step the distribution circuit reports it ran.
        actual_ratio: required "ActualPartLoadRatio" => ACTUAL_PART_LOAD_RATIO,
    }
}

hisim_component::output_ports! {
    /// The output `HeatDistributionController.__init__` declares itself.
    pub struct ControllerOutputs {
        /// `State`, the valve as 1 heating, -1 cooling, 0 shut or heating out of season.
        state: required "State" => STATE,
    }
}

hisim_component::output_ports! {
    /// The output `StartOfStepPartLoadControl.__init__` adds to the controller.
    pub struct PartLoadOutputs {
        /// `RequestedPartLoadRatio`, the fraction of the step the circuit is to run.
        requested_ratio: required "RequestedPartLoadRatio" => REQUESTED_PART_LOAD_RATIO,
    }
}
