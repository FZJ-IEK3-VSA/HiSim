//! `hisim/components/heating_curve.py`: the emitter type the space-heating controller's configuration carries.
//!
//! `MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.heat_distribution_system_type` is a sizable
//! `HeatDistributionSystemType`, resolved to one of its three wire names before a whole component sees it. Only the
//! mapping from a wire name to a member and the member's Python `repr` belong here: the configuration's generic
//! decoding, sizing and validation belong to the reader that wrote the realized configuration.

use hisim_twin::Refusal;

/// The accepted wire names, as `HeatDistributionSystemType.__members__` lists them.
const ACCEPTED_NAMES: &str = "RADIATOR, FLOORHEATING, LOW_TEMPERATURE_RADIATOR";

/// `HeatDistributionSystemType`: the emitter whose circuit the controller heats into.
///
/// Every member's wire name is also its value. Only member identity is meaningful; no ordinal is used.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HeatDistributionSystemType {
    /// `RADIATOR`: a radiator, which cannot cool the building through.
    Radiator,
    /// `FLOORHEATING`: a floor heating, the only emitter control mode 2 may cool through.
    Floorheating,
    /// `LOW_TEMPERATURE_RADIATOR`: a low-temperature radiator, which cannot cool the building through.
    LowTemperatureRadiator,
}

impl HeatDistributionSystemType {
    /// `HeatDistributionSystemType(name)`: the member a resolved configuration's wire name stands for.
    ///
    /// The reader has already decoded the sizable field; a name it did not resolve is refused here instead of
    /// reaching the component's `build()` as another emitter.
    ///
    /// # Errors
    /// A `ValueError` refusal naming the unknown name and the three names the enum has.
    pub fn from_wire(name: &str) -> Result<Self, Refusal> {
        match name {
            "RADIATOR" => Ok(Self::Radiator),
            "FLOORHEATING" => Ok(Self::Floorheating),
            "LOW_TEMPERATURE_RADIATOR" => Ok(Self::LowTemperatureRadiator),
            _ => Err(Refusal::value_error(format!(
                "{name} names no member of HeatDistributionSystemType; write one of {ACCEPTED_NAMES}."
            ))),
        }
    }

    /// Python's `repr` of the enum member, as `build()` prints it in its refusal of control mode 2.
    pub fn python_repr(self) -> &'static str {
        match self {
            Self::Radiator => "<HeatDistributionSystemType.RADIATOR: 'RADIATOR'>",
            Self::Floorheating => "<HeatDistributionSystemType.FLOORHEATING: 'FLOORHEATING'>",
            Self::LowTemperatureRadiator => {
                "<HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR: 'LOW_TEMPERATURE_RADIATOR'>"
            }
        }
    }
}
