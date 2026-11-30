//! `hisim/components/configuration.py`: the five fuels' `PhysicsConfig` properties the boiler's curve reads.
//!
//! The higher and lower heating values decide a fuel's gross-to-net ratio and whether a condensing boiler's curve is
//! stated on the GCV. Pellets and wood chips have only an NCV in `PhysicsConfig`; the boiler holds their sourced ratios
//! separately. The class's derived per-kilogram and watt-hour properties are for reports and are not read here.

use hisim_component::Refusal;
use hisim_hydronics::engine::{WATER_DENSITY_KG_PER_M3, WATER_SPECIFIC_HEAT_J_PER_KG_K};

use crate::loadtypes::LoadTypes;

/// `PELLETS_LOWER_HEATING_VALUE_IN_JOULE_PER_KG`: the pellets' NCV, in J/kg.
const PELLETS_LOWER_HEATING_VALUE_IN_JOULE_PER_KG: f64 = 18e6;
/// `PELLETS_BULK_DENSITY_IN_KG_PER_M3`: the pellets' bulk density, in kg/m³.
const PELLETS_BULK_DENSITY_IN_KG_PER_M3: f64 = 650.0;
/// `PELLETS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3`: NCV times bulk density, in J/m³.
const PELLETS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3: f64 =
    PELLETS_LOWER_HEATING_VALUE_IN_JOULE_PER_KG * PELLETS_BULK_DENSITY_IN_KG_PER_M3;
/// `WOOD_CHIPS_LOWER_HEATING_VALUE_IN_JOULE_PER_KG`: the chips' NCV at 15 % water content, in J/kg.
const WOOD_CHIPS_LOWER_HEATING_VALUE_IN_JOULE_PER_KG: f64 = 15.6e6;
/// `WOOD_CHIPS_BULK_DENSITY_IN_KG_PER_M3`: the chips' bulk density, in kg/m³.
const WOOD_CHIPS_BULK_DENSITY_IN_KG_PER_M3: f64 = 268.0;
/// `WOOD_CHIPS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3`: NCV times bulk density, in J/m³.
const WOOD_CHIPS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3: f64 =
    WOOD_CHIPS_LOWER_HEATING_VALUE_IN_JOULE_PER_KG * WOOD_CHIPS_BULK_DENSITY_IN_KG_PER_M3;

/// `PhysicsConfig`: the properties of one energy carrier, in the units the Python dataclass declares.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PhysicsConfig {
    /// `density_in_kg_per_m3`: the carrier's density, in kg/m³.
    pub density_in_kg_per_m3: f64,
    /// `lower_heating_value_in_joule_per_m3`: the NCV, in J/m³.
    pub lower_heating_value_in_joule_per_m3: f64,
    /// `higher_heating_value_in_joule_per_m3`: the GCV, in J/m³.
    pub higher_heating_value_in_joule_per_m3: f64,
    /// `specific_heat_capacity_in_joule_per_kg_per_kelvin`: the carrier's `c`, in J/(kg K).
    pub specific_heat_capacity_in_joule_per_kg_per_kelvin: f64,
}

impl PhysicsConfig {
    /// `PhysicsConfig.get_properties_for_energy_carrier`: the row Python's classmethod returns for one carrier.
    ///
    /// Every heating value keeps Python's multiplication by its power of ten in its place, so a ratio of the two has
    /// the same bits as Python's. Water's row reads the two constants of `hisim-hydronics`.
    ///
    /// # Errors
    /// A `ValueError` refusal for a carrier the Python classmethod has no row for.
    pub fn get_properties_for_energy_carrier(energy_carrier: LoadTypes) -> Result<Self, Refusal> {
        match energy_carrier {
            LoadTypes::Gas => Ok(Self {
                density_in_kg_per_m3: 0.71750,
                lower_heating_value_in_joule_per_m3: 35.895 * 1e6,
                higher_heating_value_in_joule_per_m3: 39.819 * 1e6,
                specific_heat_capacity_in_joule_per_kg_per_kelvin: 2190.0,
            }),
            LoadTypes::GreenHydrogen => Ok(Self {
                density_in_kg_per_m3: 0.08989,
                lower_heating_value_in_joule_per_m3: 10.783 * 1e6,
                higher_heating_value_in_joule_per_m3: 12.745 * 1e6,
                specific_heat_capacity_in_joule_per_kg_per_kelvin: 14200.0,
            }),
            LoadTypes::Oil => Ok(Self {
                density_in_kg_per_m3: 0.83 * 1e3,
                lower_heating_value_in_joule_per_m3: 35.358 * 1e9,
                higher_heating_value_in_joule_per_m3: 37.682 * 1e9,
                specific_heat_capacity_in_joule_per_kg_per_kelvin: 1970.0,
            }),
            LoadTypes::Pellets => Ok(Self {
                density_in_kg_per_m3: PELLETS_BULK_DENSITY_IN_KG_PER_M3,
                lower_heating_value_in_joule_per_m3: PELLETS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3,
                higher_heating_value_in_joule_per_m3: PELLETS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3,
                specific_heat_capacity_in_joule_per_kg_per_kelvin: 2500.0,
            }),
            LoadTypes::WoodChips => Ok(Self {
                density_in_kg_per_m3: WOOD_CHIPS_BULK_DENSITY_IN_KG_PER_M3,
                lower_heating_value_in_joule_per_m3: WOOD_CHIPS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3,
                higher_heating_value_in_joule_per_m3: WOOD_CHIPS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3,
                specific_heat_capacity_in_joule_per_kg_per_kelvin: 2000.0,
            }),
            LoadTypes::Water => Ok(Self {
                density_in_kg_per_m3: WATER_DENSITY_KG_PER_M3,
                lower_heating_value_in_joule_per_m3: 0.0,
                higher_heating_value_in_joule_per_m3: 0.0,
                specific_heat_capacity_in_joule_per_kg_per_kelvin: WATER_SPECIFIC_HEAT_J_PER_KG_K,
            }),
            _ => Err(Refusal::value_error(format!(
                "Energy carrier {} not implemented in PhysicsConfig yet.",
                energy_carrier.python_str()
            ))),
        }
    }
}
