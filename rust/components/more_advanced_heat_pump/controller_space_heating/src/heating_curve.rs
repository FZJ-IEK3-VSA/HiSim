//! `hisim/components/heating_curve.py`: the emitter type the space-heating controller's configuration carries.
//!
//! `MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.heat_distribution_system_type` is a sizable
//! `HeatDistributionSystemType`, resolved to one of its three wire names before a whole component sees it. The enum
//! belongs to a Python module of the components, not to `hisim/loadtypes.py`, so its mirror stays here, declared with
//! the shared `python_enum!` macro. The member's Python `repr` belongs here because `build()` prints it in its own
//! refusal. The configuration's generic decoding, sizing and validation belong to the reader that wrote the realized
//! configuration.

hisim_component::python_enum! {
    /// `HeatDistributionSystemType`: the emitter whose circuit the controller heats into.
    ///
    /// Every member carries its own name as its value. Only member identity is meaningful; no ordinal is used.
    pub enum HeatDistributionSystemType = "HeatDistributionSystemType" {
        Radiator = ("RADIATOR", "RADIATOR", ["RADIATOR"]),
        Floorheating = ("FLOORHEATING", "FLOORHEATING", ["FLOORHEATING"]),
        LowTemperatureRadiator = (
            "LOW_TEMPERATURE_RADIATOR",
            "LOW_TEMPERATURE_RADIATOR",
            ["LOW_TEMPERATURE_RADIATOR"]
        ),
    }
}

impl HeatDistributionSystemType {
    /// Python's `repr` of the enum member, as `build()` prints it in its refusal of control mode 2.
    pub fn enum_member_repr(self) -> String {
        format!("<{}: '{}'>", self.qualified_name(), self.value())
    }
}
