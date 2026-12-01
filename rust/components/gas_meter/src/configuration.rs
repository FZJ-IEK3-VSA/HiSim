//! `hisim/components/configuration.py`: `PhysicsConfig` of the two gases this meter can measure.
//!
//! `EnergyPort.lower_heating_value_in_joule_per_kg` asks `PhysicsConfig.get_properties_for_energy_carrier` for the
//! fuel's properties; `PhysicsConfig.__post_init__` derives the lower heating value per kilogram by dividing the one
//! per cubic metre by the density. Only that derived value reaches `GasMeter.__init__`, but the four stated
//! properties are kept as Python states them, so a change of a fuel's heating value has one place to follow.

use hisim_component::Refusal;

use crate::loadtypes::LoadTypes;

/// `PhysicsConfig.get_properties_for_energy_carrier(LoadTypes.GAS)`: natural gas, in methane's values.
pub const NATURAL_GAS_DENSITY_IN_KG_PER_M3: f64 = 0.71750;
/// Natural gas's lower heating value per cubic metre, in J/m³, as `35.895 * 1e6` writes it in Python.
pub const NATURAL_GAS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3: f64 = 35.895 * 1e6;
/// Natural gas's higher heating value per cubic metre, in J/m³, as `39.819 * 1e6` writes it in Python.
pub const NATURAL_GAS_HIGHER_HEATING_VALUE_IN_JOULE_PER_M3: f64 = 39.819 * 1e6;
/// Natural gas's specific heat capacity, in J/(kg K).
pub const NATURAL_GAS_SPECIFIC_HEAT_CAPACITY_IN_JOULE_PER_KG_PER_KELVIN: f64 = 2190.0;

/// `PhysicsConfig.get_properties_for_energy_carrier(LoadTypes.GREEN_HYDROGEN)`: hydrogen's values.
pub const GREEN_HYDROGEN_DENSITY_IN_KG_PER_M3: f64 = 0.08989;
/// Hydrogen's lower heating value per cubic metre, in J/m³, as `10.783 * 1e6` writes it in Python.
pub const GREEN_HYDROGEN_LOWER_HEATING_VALUE_IN_JOULE_PER_M3: f64 = 10.783 * 1e6;
/// Hydrogen's higher heating value per cubic metre, in J/m³, as `12.745 * 1e6` writes it in Python.
pub const GREEN_HYDROGEN_HIGHER_HEATING_VALUE_IN_JOULE_PER_M3: f64 = 12.745 * 1e6;
/// Hydrogen's specific heat capacity, in J/(kg K).
pub const GREEN_HYDROGEN_SPECIFIC_HEAT_CAPACITY_IN_JOULE_PER_KG_PER_KELVIN: f64 = 14200.0;

/// `PhysicsConfig`: the stated properties of one energy carrier and the value `__post_init__` derives from them.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PhysicsConfig {
    /// `density_in_kg_per_m3`: the fuel's density, in kg/m³.
    pub density_in_kg_per_m3: f64,
    /// `lower_heating_value_in_joule_per_m3`: the net calorific value per cubic metre, in J/m³.
    pub lower_heating_value_in_joule_per_m3: f64,
    /// `higher_heating_value_in_joule_per_m3`: the gross calorific value per cubic metre, in J/m³.
    pub higher_heating_value_in_joule_per_m3: f64,
    /// `specific_heat_capacity_in_joule_per_kg_per_kelvin`: the fuel's `c`, in J/(kg K).
    pub specific_heat_capacity_in_joule_per_kg_per_kelvin: f64,
    /// `lower_heating_value_in_joule_per_kg`: `lower_heating_value_in_joule_per_m3 / density_in_kg_per_m3`.
    pub lower_heating_value_in_joule_per_kg: f64,
}

impl PhysicsConfig {
    /// `PhysicsConfig.get_properties_for_energy_carrier`: the branch of one of the two gases this meter measures.
    ///
    /// Python refuses a carrier it has no branch for; the other branches of the class's table do not reach this
    /// component, which checks its gas before it asks.
    ///
    /// # Errors
    /// A `ValueError` refusal, with Python's message, for a carrier the class's table does not hold.
    pub fn get_properties_for_energy_carrier(energy_carrier: LoadTypes) -> Result<Self, Refusal> {
        let (density, lower, higher, heat_capacity) = match energy_carrier {
            LoadTypes::Gas => (
                NATURAL_GAS_DENSITY_IN_KG_PER_M3,
                NATURAL_GAS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3,
                NATURAL_GAS_HIGHER_HEATING_VALUE_IN_JOULE_PER_M3,
                NATURAL_GAS_SPECIFIC_HEAT_CAPACITY_IN_JOULE_PER_KG_PER_KELVIN,
            ),
            LoadTypes::GreenHydrogen => (
                GREEN_HYDROGEN_DENSITY_IN_KG_PER_M3,
                GREEN_HYDROGEN_LOWER_HEATING_VALUE_IN_JOULE_PER_M3,
                GREEN_HYDROGEN_HIGHER_HEATING_VALUE_IN_JOULE_PER_M3,
                GREEN_HYDROGEN_SPECIFIC_HEAT_CAPACITY_IN_JOULE_PER_KG_PER_KELVIN,
            ),
            other => {
                return Err(Refusal::value_error(format!(
                    "Energy carrier {} not implemented in PhysicsConfig yet.",
                    other.python_str()
                )))
            }
        };
        Ok(Self {
            density_in_kg_per_m3: density,
            lower_heating_value_in_joule_per_m3: lower,
            higher_heating_value_in_joule_per_m3: higher,
            specific_heat_capacity_in_joule_per_kg_per_kelvin: heat_capacity,
            lower_heating_value_in_joule_per_kg: lower / density,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// `PhysicsConfig.__post_init__` divides a fuel's stated lower heating value per cubic metre by its stated
    /// density: 35.895 MJ/m³ ÷ 0.7175 kg/m³ for natural gas, 10.783 MJ/m³ ÷ 0.08989 kg/m³ for hydrogen. A fuel's
    /// gross heating value is the larger of its two stated values, and a carrier with no row is refused with
    /// Python's class and message. Catches a property set that skips the density division, uses the gross value,
    /// swaps the two fuels' rows, or silently returns properties for a carrier with no stated row.
    #[test]
    fn a_fuels_joules_per_kilogram_are_its_stated_joules_per_cubic_metre_over_its_density() {
        for (gas, density, joule_per_cubic_metre) in [
            (LoadTypes::Gas, 0.71750, 35.895 * 1e6), // source: hisim/components/configuration.py, PhysicsConfig GAS
            (LoadTypes::GreenHydrogen, 0.08989, 10.783 * 1e6), // source: hisim/components/configuration.py, PhysicsConfig GREEN_HYDROGEN
        ] {
            let properties = PhysicsConfig::get_properties_for_energy_carrier(gas).expect("a fuel");
            assert_eq!(properties.density_in_kg_per_m3, density, "{gas:?}");
            assert_eq!(properties.lower_heating_value_in_joule_per_m3, joule_per_cubic_metre, "{gas:?}");
            assert_eq!(
                properties.lower_heating_value_in_joule_per_kg,
                joule_per_cubic_metre / density,
                "{gas:?}: J/m³ ÷ kg/m³ is J/kg"
            );
            assert!(properties.higher_heating_value_in_joule_per_m3 > joule_per_cubic_metre, "{gas:?}");
        }
        let refusal = PhysicsConfig::get_properties_for_energy_carrier(LoadTypes::Water).expect_err("no water branch");
        assert_eq!(refusal.class_name, "ValueError");
        assert_eq!(refusal.message, "Energy carrier LoadTypes.WATER not implemented in PhysicsConfig yet.");
    }
}
