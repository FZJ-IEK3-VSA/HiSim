//! `hisim/components/heating_curve.py`: `HeatDistributionSystemType`, the emitter type in `HeatDistributionConfig`.
//!
//! The distribution system's step uses none of the emitter's design point; the realized configuration carries one of
//! the three member names, which `hisim_component::Fields::wire_enum` maps to this Rust enum.

use hisim_component::{WireEnum, WireEnumMember};

/// `HeatDistributionSystemType`: the emitter whose design point the heating curve is drawn for.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HeatDistributionSystemType {
    /// `RADIATOR`: a radiator, designed for 70/55 °C.
    Radiator,
    /// `FLOORHEATING`: a floor heating, designed for 35/28 °C.
    Floorheating,
    /// `LOW_TEMPERATURE_RADIATOR`: a low-temperature radiator, designed for 55/45 °C.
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
