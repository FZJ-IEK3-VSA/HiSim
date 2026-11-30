//! `hisim/components/configuration.py`: the `PhysicsConfig` properties of water that `HeatDistribution.build` reads.
//!
//! `build` asks `PhysicsConfig.get_properties_for_energy_carrier(energy_carrier=LoadTypes.WATER)` for water's density
//! and specific heat capacity and keeps those two values. The Python class also derives a specific volume, heating
//! values and a Wh capacity in `__post_init__`; the distribution circuit reads none of them, so only the water branch
//! is mirrored here. The two constants come from `hisim-hydronics`, the twin of `hisim/hydronics.py`'s `Water`.

use hisim_hydronics::engine::{WATER_DENSITY_KG_PER_M3, WATER_SPECIFIC_HEAT_J_PER_KG_K};

/// `LoadTypes`: the energy carriers `PhysicsConfig` knows, of which `HeatDistribution.build` asks for water.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LoadTypes {
    /// `LoadTypes.WATER`: water, the fluid of the distribution circuit.
    Water,
}

/// `PhysicsConfig`: the two water properties `HeatDistribution.build` keeps on the component.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PhysicsConfig {
    /// `density_in_kg_per_m3`: water's density, in kg/m³.
    pub density_in_kg_per_m3: f64,
    /// `specific_heat_capacity_in_joule_per_kg_per_kelvin`: water's `c`, in J/(kg K).
    pub specific_heat_capacity_in_joule_per_kg_per_kelvin: f64,
}

impl PhysicsConfig {
    /// `PhysicsConfig.get_properties_for_energy_carrier`: water's properties, the one branch `build` calls.
    ///
    /// Python refuses a carrier it has no branch for; Rust's `LoadTypes` holds only the carrier this component asks
    /// for, so there is no unknown branch to refuse here.
    pub fn get_properties_for_energy_carrier(energy_carrier: LoadTypes) -> Self {
        match energy_carrier {
            LoadTypes::Water => Self {
                density_in_kg_per_m3: WATER_DENSITY_KG_PER_M3,
                specific_heat_capacity_in_joule_per_kg_per_kelvin: WATER_SPECIFIC_HEAT_J_PER_KG_K,
            },
        }
    }
}
