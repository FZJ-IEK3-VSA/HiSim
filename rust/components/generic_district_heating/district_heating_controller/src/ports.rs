//! The ports of `DistrictHeatingController` (`hisim/components/generic_district_heating.py`), bound by name to their
//! positions in the hand-over's input and output lists once, at construction.
//!
//! Fields keep the Python channel names without the `_channel` suffix. Three inputs and three outputs are declared in
//! every configuration; the tank's start-of-step temperature input and the hot-water supply set-temperature output are
//! declared only with `with_domestic_hot_water_preparation`. Those two live in separate structs held as `Option`, bound
//! exactly when the Python `__init__` declares them, so a configuration without hot water never reads a missing port.
//! An input left without a source reads 0.0 from the simulator's value list; that is a matter of the value, not of its
//! position, so no input is optional here.

use hisim_component::{Handover, Refusal};

hisim_component::input_ports! {
    /// The inputs `__init__` declares in every configuration, in its order.
    pub struct DistrictHeatingControllerInputs {
        /// `WaterTemperatureInputFromHeatDistributionSystem`: the distribution water's temperature, in °C.
        water_temperature_input_channel_sh: required "WaterTemperatureInputFromHeatDistributionSystem",
        /// `SpaceHeatingSupplyTemperatureSetInCelsius`: the heating curve's set temperature, in °C.
        supply_temperature_set_channel: required "SpaceHeatingSupplyTemperatureSetInCelsius",
        /// `HeatingSeason`: 1 in the heating season and 0 outside it; above 0.5 counts as the season.
        heating_season_channel: required "HeatingSeason",
    }
}

hisim_component::input_ports! {
    /// The input `__init__` declares only with domestic hot-water preparation.
    pub struct HotWaterInputs {
        /// `WaterTemperatureInputFromWarmWaterStorage`: the tank's start-of-step temperature, in °C.
        water_temperature_input_channel_dhw: required "WaterTemperatureInputFromWarmWaterStorage",
    }
}

hisim_component::output_ports! {
    /// The outputs `__init__` declares in every configuration; binding is by name, so their positions do not matter.
    pub struct DistrictHeatingControllerOutputs {
        /// `DeltaTemperatureNeededForDHW`: the lift the hot-water charge asks for, in K.
        delta_temperature_for_dhw_to_district_heating_channel: required "DeltaTemperatureNeededForDHW",
        /// `DeltaTemperatureNeededForSH`: the lift space heating asks for, in K.
        delta_temperature_for_sh_to_district_heating_channel: required "DeltaTemperatureNeededForSH",
        /// `HeatingMode`: the decided mode's value, 0 to 3, as a float.
        heating_mode_output_channel: required "HeatingMode",
    }
}

hisim_component::output_ports! {
    /// The output `__init__` declares only with domestic hot-water preparation.
    pub struct HotWaterOutputs {
        /// `SupplyTemperatureSetForDHWInCelsius`: the tank's temperature plus the hot-water lift, in °C.
        supply_temperature_set_for_dhw_in_celsius_channel: required "SupplyTemperatureSetForDHWInCelsius",
    }
}

/// All ports of one configuration, bound to their positions once.
#[derive(Debug, Clone, Copy)]
pub struct DistrictHeatingControllerPorts {
    /// The inputs every configuration declares.
    pub inputs: DistrictHeatingControllerInputs,
    /// The tank's temperature input, only with domestic hot-water preparation.
    pub hot_water_inputs: Option<HotWaterInputs>,
    /// The outputs every configuration declares.
    pub outputs: DistrictHeatingControllerOutputs,
    /// The hot-water supply set temperature, only with domestic hot-water preparation.
    pub hot_water_outputs: Option<HotWaterOutputs>,
}

impl DistrictHeatingControllerPorts {
    /// `__init__`'s port declarations: bind the ports of every configuration, then the hot-water two when the
    /// configuration prepares domestic hot water.
    ///
    /// # Errors
    /// A `ValueError` refusal for the first declared port the hand-over lacks.
    pub fn bind(handover: &Handover, with_domestic_hot_water_preparation: bool) -> Result<Self, Refusal> {
        let inputs = DistrictHeatingControllerInputs::bind(handover)?;
        let outputs = DistrictHeatingControllerOutputs::bind(handover)?;
        let hot_water_inputs =
            if with_domestic_hot_water_preparation { Some(HotWaterInputs::bind(handover)?) } else { None };
        let hot_water_outputs =
            if with_domestic_hot_water_preparation { Some(HotWaterOutputs::bind(handover)?) } else { None };
        Ok(Self { inputs, hot_water_inputs, outputs, hot_water_outputs })
    }
}
