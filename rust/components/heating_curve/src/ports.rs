//! The ports of `HeatingCurveController` (`hisim/components/heating_curve.py`), bound to their positions in the
//! hand-over's input and output lists once, at construction.
//!
//! Fields keep the Python channel attribute names without the `_channel` suffix. Both inputs are always declared;
//! the raise is declared `mandatory=False`, so a setup without an energy manager leaves it unconnected and Python's
//! `stsv.get_input_value` reads 0.0 there. Both outputs are set by every free pass and by no forced pass.
//!
//! Each `=> CONSTANT` is the one spelling of a port's Python field name; the step binds it and
//! [`crate::declaration`] declares it under the same constant.

hisim_component::input_ports! {
    /// The two inputs `HeatingCurveController.__init__` declares, in its order.
    pub struct HeatingCurveInputs {
        /// `daily_average_outside_temperature_channel`: the day's mean outside temperature, in °C.
        daily_average_outside_temperature: required "DailyAverageOutsideTemperature" =>
            DAILY_AVERAGE_OUTSIDE_TEMPERATURE,
        /// `building_temperature_modifier_channel`: the energy manager's raise of the room set temperature, in K.
        building_temperature_modifier: required "BuildingTemperatureModifierInKelvin" =>
            BUILDING_TEMPERATURE_MODIFIER,
    }
}

hisim_component::output_ports! {
    /// The two outputs `HeatingCurveController.__init__` declares, in its order.
    pub struct HeatingCurveOutputs {
        /// `supply_temperature_set_channel`: the supply temperature the circuit needs, in °C.
        supply_temperature_set: required "SpaceHeatingSupplyTemperatureSetInCelsius" =>
            SPACE_HEATING_SUPPLY_TEMPERATURE_SET,
        /// `heating_season_channel`: 1.0 on a day in the heating season, else 0.0, dimensionless.
        heating_season: required "HeatingSeason" => HEATING_SEASON,
    }
}
