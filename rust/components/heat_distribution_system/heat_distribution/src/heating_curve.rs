//! `hisim/components/heating_curve.py`: `HeatDistributionSystemType`, the emitter type in `HeatDistributionConfig`.
//!
//! The distribution system's step uses none of the emitter's design point; the realized configuration carries one of
//! the three member names, which `hisim_component::Fields::wire_enum` maps to this Rust enum. The class belongs to a
//! Python module of the components, not to `hisim/loadtypes.py`, so its mirror stays here, declared with the shared
//! [`python_enum!`](hisim_component::python_enum) macro.

hisim_component::python_enum! {
    /// `HeatDistributionSystemType`: the emitter whose design point the heating curve is drawn for.
    pub enum HeatDistributionSystemType = "HeatDistributionSystemType" {
        Radiator = ("RADIATOR", "RADIATOR", ["RADIATOR"]),
        Floorheating = ("FLOORHEATING", "FLOORHEATING", ["FLOORHEATING"]),
        LowTemperatureRadiator = ("LOW_TEMPERATURE_RADIATOR", "LOW_TEMPERATURE_RADIATOR", ["LOW_TEMPERATURE_RADIATOR"]),
    }
}
