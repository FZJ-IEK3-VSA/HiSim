//! `hisim/components/configuration.py`: the `PhysicsConfig` properties of water that `HeatDistribution.build` reads.
//!
//! `build` asks `PhysicsConfig.get_properties_for_energy_carrier(energy_carrier=LoadTypes.WATER)` for water's density
//! and specific heat capacity and keeps those two values. The Python class also derives a specific volume, heating
//! values and a Wh capacity in `__post_init__`; the distribution circuit reads none of them, so only the water branch
//! is mirrored here. The two constants come from `hisim-hydronics`, the twin of `hisim/hydronics.py`'s `Water`.
//! The carrier is the shared mirror of `hisim/loadtypes.py`, so no crate holds its own spelling of `LoadTypes`.

use hisim_component::loadtypes::LoadTypes;
use hisim_component::Refusal;
use hisim_hydronics::engine::{WATER_DENSITY_KG_PER_M3, WATER_SPECIFIC_HEAT_J_PER_KG_K};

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
    /// Python's classmethod refuses a carrier it has no row for; the shared `LoadTypes` holds every member of the
    /// Python enum, so every other member keeps that refusal instead of a second, smaller mirror of the enum.
    ///
    /// # Errors
    /// A `ValueError` refusal naming a carrier the Python classmethod has no row for.
    pub fn get_properties_for_energy_carrier(energy_carrier: LoadTypes) -> Result<Self, Refusal> {
        match energy_carrier {
            LoadTypes::Water => Ok(Self {
                density_in_kg_per_m3: WATER_DENSITY_KG_PER_M3,
                specific_heat_capacity_in_joule_per_kg_per_kelvin: WATER_SPECIFIC_HEAT_J_PER_KG_K,
            }),
            other => Err(Refusal::value_error(format!(
                "Energy carrier {} not implemented in PhysicsConfig yet.",
                other.qualified_name()
            ))),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// `build` asks for water, whose two properties are the hydronics library's; every other carrier of the shared
    /// enum keeps Python's `ValueError` instead of receiving water's row by mistake.
    #[test]
    fn water_is_the_only_carrier_the_distribution_circuit_asks_for() {
        let water = PhysicsConfig::get_properties_for_energy_carrier(LoadTypes::Water).expect("water's row");
        assert_eq!(water.density_in_kg_per_m3, WATER_DENSITY_KG_PER_M3);
        assert_eq!(water.specific_heat_capacity_in_joule_per_kg_per_kelvin, WATER_SPECIFIC_HEAT_J_PER_KG_K);
        let error = PhysicsConfig::get_properties_for_energy_carrier(LoadTypes::Gas).expect_err("no gas row");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("LoadTypes.GAS"), "{error}");
    }
}
