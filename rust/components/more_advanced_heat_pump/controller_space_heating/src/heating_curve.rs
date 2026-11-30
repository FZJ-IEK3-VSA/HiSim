//! `hisim/components/heating_curve.py`: the emitter type the space-heating controller's configuration carries.
//!
//! `MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.heat_distribution_system_type` is a sizable
//! `HeatDistributionSystemType`, resolved to one of its three wire names before a whole component sees it. The enum's
//! wire spellings are declared once with `hisim_component::WireEnum`; the member's Python `repr` belongs here because
//! `build()` prints it in its own refusal. The configuration's generic decoding, sizing and validation belong to the
//! reader that wrote the realized configuration.

use hisim_component::{WireEnum, WireEnumMember};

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

impl WireEnum for HeatDistributionSystemType {
    const PYTHON_NAME: &'static str = "HeatDistributionSystemType";
    const MEMBERS: &'static [Self] = &[Self::Radiator, Self::Floorheating, Self::LowTemperatureRadiator];

    fn wire_member(self) -> WireEnumMember<Self> {
        match self {
            Self::Radiator => WireEnumMember::new("RADIATOR", "RADIATOR", &["RADIATOR"], self),
            Self::Floorheating => WireEnumMember::new("FLOORHEATING", "FLOORHEATING", &["FLOORHEATING"], self),
            Self::LowTemperatureRadiator => WireEnumMember::new(
                "LOW_TEMPERATURE_RADIATOR",
                "LOW_TEMPERATURE_RADIATOR",
                &["LOW_TEMPERATURE_RADIATOR"],
                self,
            ),
        }
    }
}

impl HeatDistributionSystemType {
    /// Python's `repr` of the enum member, as `build()` prints it in its refusal of control mode 2.
    pub fn enum_member_repr(self) -> &'static str {
        match self {
            Self::Radiator => "<HeatDistributionSystemType.RADIATOR: 'RADIATOR'>",
            Self::Floorheating => "<HeatDistributionSystemType.FLOORHEATING: 'FLOORHEATING'>",
            Self::LowTemperatureRadiator => {
                "<HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR: 'LOW_TEMPERATURE_RADIATOR'>"
            }
        }
    }
}
