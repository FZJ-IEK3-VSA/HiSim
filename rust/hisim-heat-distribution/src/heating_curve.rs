//! `hisim/components/heating_curve.py`: `HeatDistributionSystemType`, the emitter type in `HeatDistributionConfig`.
//!
//! The distribution system's step uses none of the emitter's design point; `HeatDistributionConfig.from_dict` still
//! decodes and validates the type, and `Component.__init__` refuses a configuration that leaves it `AUTO`. Only the
//! three member names are mirrored here, so the configuration parser can refuse a name Python's enum has no member of.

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

impl HeatDistributionSystemType {
    /// `HeatDistributionSystemType(value)`: the member whose name a resolved configuration spells out.
    ///
    /// `AUTO` is the sizable field's sentinel, not a member: the configuration parser handles it before it calls
    /// this method, and `Component.__init__` refuses it as an unresolved field.
    pub fn from_name(name: &str) -> Option<Self> {
        match name {
            "RADIATOR" => Some(Self::Radiator),
            "FLOORHEATING" => Some(Self::Floorheating),
            "LOW_TEMPERATURE_RADIATOR" => Some(Self::LowTemperatureRadiator),
            _ => None,
        }
    }
}
