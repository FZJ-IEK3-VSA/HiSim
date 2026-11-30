//! `hisim/components/configuration.py`: the one water property the heat distribution controller's sizing fact reads.
//!
//! `PhysicsConfig.get_properties_for_energy_carrier(energy_carrier=LoadTypes.WATER)` returns the properties of water;
//! `HeatDistributionControllerInformation.water_mass_flow_rate_for` uses the specific heat capacity alone. The Python
//! properties also derive a specific volume, heating values and a Wh capacity in `__post_init__`; the controller
//! reads none of them, so only that one branch and its constant are mirrored here.

/// `PhysicsConfig.water.specific_heat_capacity_in_joule_per_kg_per_kelvin`: water's `c`, in J/(kg K).
const WATER_SPECIFIC_HEAT_CAPACITY_IN_JOULE_PER_KG_PER_KELVIN: f64 = 4180.0;

/// `LoadTypes`: the energy carriers `PhysicsConfig` knows, of which the controller asks for water.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LoadTypes {
    /// `LoadTypes.WATER`: water, the fluid of the emitter circuit.
    Water,
}

/// `PhysicsConfig`: the water property `HeatDistributionControllerInformation` reads.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PhysicsConfig {
    /// `specific_heat_capacity_in_joule_per_kg_per_kelvin`, in J/(kg K).
    pub specific_heat_capacity_in_joule_per_kg_per_kelvin: f64,
}

impl PhysicsConfig {
    /// `PhysicsConfig.get_properties_for_energy_carrier`: water's properties, the one branch the sizing fact calls.
    ///
    /// Python refuses a carrier it has no branch for; [`LoadTypes`] holds only the carrier this component asks for,
    /// so no unknown branch can reach this method.
    pub fn get_properties_for_energy_carrier(energy_carrier: LoadTypes) -> Self {
        match energy_carrier {
            LoadTypes::Water => Self {
                specific_heat_capacity_in_joule_per_kg_per_kelvin:
                    WATER_SPECIFIC_HEAT_CAPACITY_IN_JOULE_PER_KG_PER_KELVIN,
            },
        }
    }
}
