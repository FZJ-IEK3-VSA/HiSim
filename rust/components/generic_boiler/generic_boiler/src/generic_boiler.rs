//! `hisim/components/generic_boiler.py`: the whole `GenericBoiler` component in plain Rust.
//!
//! [`GenericBoilerTwin`] mirrors `GenericBoilerConfig`'s realized fields, `BoilerEfficiencySources`, `BurnerModulation`,
//! `BurnerTimes`, `GenericBoiler.__init__`, `build`, `i_prepare_simulation`, `i_simulate`, `i_save_state` and
//! `i_restore_state`. Python's operations and order are kept, including its `min`, `max`, `math.floor`, `math.log10`
//! and the divisions that raise `ZeroDivisionError`. The two burner states, committed and current, are the only memory.

use hisim_component::numbers::{py_float_repr, py_floor, py_max, py_min};
use hisim_component::state::StateField;
use hisim_component::{
    Component, Fields, Handover, Kind, Memento, Outputs, Refusal, SimulationParameters, StateRecord, StateValue, Step,
    WireEnum, WireEnumMember,
};
use hisim_hydronics::engine::{
    capped_hot_water_supply_temperature_c, fluid_stream_at_part_load, fluid_stream_carrying,
    throttled_supply_temperature_c, FluidStream, JOULES_PER_WATT_HOUR, WATER_SPECIFIC_HEAT_J_PER_KG_K,
};
use serde_json::Value;

use crate::configuration::PhysicsConfig;
use crate::loadtypes::{CalorificBasis, LoadTypes};
use crate::part_load::PartLoadCommand;
use crate::ports::{BoilerCircuitChannels, GenericBoilerInputs, GenericBoilerOutputs};
use crate::pumps::{py_div, ControllerLiftPump, OperatingPointRequest, PumpOperatingPoint, PumpSizingRequest};

/// `HeatingMode.OFF.value`: the controller asks for no fire.
const OFF_OPERATING_MODE: f64 = 0.0;
/// `HeatingMode.SPACE_HEATING.value`: the controller fires the space-heating circuit.
const SPACE_HEATING_OPERATING_MODE: f64 = 1.0;
/// `HeatingMode.DOMESTIC_HOT_WATER.value`: the controller fires the hot-water circuit.
const HOT_WATER_OPERATING_MODE: f64 = 2.0;
/// The snapshot's path prefix of `committed_burner_state`.
const COMMITTED_BURNER_STATE_PREFIX: &str = "committed_burner_state.";
/// The snapshot's path prefix of `burner_state`.
const BURNER_STATE_PREFIX: &str = "burner_state.";

/// `BoilerType`: a conventional boiler loses the flue gas's latent heat; a condensing one recovers it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BoilerType {
    /// `CONVENTIONAL = "CONVENTIONAL"`.
    Conventional,
    /// `CONDENSING = "CONDENSING"`.
    Condensing,
}

impl WireEnum for BoilerType {
    const PYTHON_NAME: &'static str = "BoilerType";
    const MEMBERS: &'static [Self] = &[Self::Conventional, Self::Condensing];

    fn wire_member(self) -> WireEnumMember<Self> {
        match self {
            Self::Conventional => WireEnumMember::new("CONVENTIONAL", "CONVENTIONAL", &["CONVENTIONAL"], self),
            Self::Condensing => WireEnumMember::new("CONDENSING", "CONDENSING", &["CONDENSING"], self),
        }
    }
}

/// `BoilerVintage`: which generation of boilers an efficiency row describes.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BoilerVintage {
    /// IWU 2002's 1970s row.
    Seventies,
    /// IWU 2002's 1980s row.
    Eighties,
    /// IWU 2002's 1990s row.
    Nineties,
    /// A current product's Ecodesign fiche.
    Current,
}

impl BoilerVintage {
    /// `BoilerVintage.of_installation_year`: the row of an installation year, or of a current boiler when it is `None`.
    pub fn of_installation_year(installation_year: Option<i64>) -> Self {
        let Some(year) = installation_year else {
            return Self::Current;
        };
        if year >= InstallationYearBands::FIRST_YEAR_OF_CURRENT_BOILERS {
            return Self::Current;
        }
        if year >= InstallationYearBands::FIRST_YEAR_OF_THE_NINETIES {
            return Self::Nineties;
        }
        if year >= InstallationYearBands::FIRST_YEAR_OF_THE_EIGHTIES {
            return Self::Eighties;
        }
        Self::Seventies
    }
}

/// `InstallationYearBands`: the first installation year of every `BoilerVintage`.
pub struct InstallationYearBands;

impl InstallationYearBands {
    /// `FIRST_YEAR_OF_THE_EIGHTIES`: IWU 2002's "80er Jahre" rows.
    pub const FIRST_YEAR_OF_THE_EIGHTIES: i64 = 1980;
    /// `FIRST_YEAR_OF_THE_NINETIES`: IWU 2002's "90er Jahre" rows.
    pub const FIRST_YEAR_OF_THE_NINETIES: i64 = 1990;
    /// `FIRST_YEAR_OF_CURRENT_BOILERS`: from 2000 on, a current product's fiche.
    pub const FIRST_YEAR_OF_CURRENT_BOILERS: i64 = 2000;
}

/// `EfficiencyTestPoints`: one source's full-load and 30 %-load test efficiencies, and their calorific basis.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct EfficiencyTestPoints {
    /// `efficiency_at_full_load`: `eta_100`, dimensionless.
    pub efficiency_at_full_load: f64,
    /// `efficiency_at_part_load`: `eta_30`, dimensionless.
    pub efficiency_at_part_load: f64,
    /// `calorific_basis`: the basis both efficiencies are stated on.
    pub calorific_basis: CalorificBasis,
    /// `condensing_gain_on_gross_basis_per_kelvin`: the gain per K below the full-load test return, on the GCV.
    pub condensing_gain_on_gross_basis_per_kelvin: f64,
    /// `follows_size_law`: whether IWU 2002's eq. 2-1 moves both points to the boiler's size.
    pub follows_size_law: bool,
}

/// `CombustionEfficiencyCurve`: `eta(beta, T)` on one calorific basis, linear in load with a condensing return term.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CombustionEfficiencyCurve {
    /// `efficiency_at_full_load`: `eta_100` at the full-load test return, dimensionless.
    pub efficiency_at_full_load: f64,
    /// `efficiency_at_part_load`: `eta_30` at the part-load test return, dimensionless.
    pub efficiency_at_part_load: f64,
    /// `condensing_gain_per_kelvin`: `g`, the gain per K below the full-load test return.
    pub condensing_gain_per_kelvin: f64,
}

impl CombustionEfficiencyCurve {
    /// `RETURN_TEMPERATURE_AT_FULL_LOAD_TEST_IN_CELSIUS`: the 80/60 °C test's return, in °C.
    pub const RETURN_TEMPERATURE_AT_FULL_LOAD_TEST_IN_CELSIUS: f64 = 60.0;
    /// `RETURN_TEMPERATURE_AT_PART_LOAD_TEST_IN_CELSIUS`: a condensing boiler's 30 °C test return, in °C.
    pub const RETURN_TEMPERATURE_AT_PART_LOAD_TEST_IN_CELSIUS: f64 = 30.0;
    /// `PART_LOAD_TEST_RATIO`: 30 % of the rated output.
    pub const PART_LOAD_TEST_RATIO: f64 = 0.3;
    /// `SEASONAL_WEIGHT_OF_PART_LOAD`: the active-mode seasonal efficiency's weight of `eta_30`.
    pub const SEASONAL_WEIGHT_OF_PART_LOAD: f64 = 0.85;
    /// `SEASONAL_WEIGHT_OF_FULL_LOAD`: the active-mode seasonal efficiency's weight of `eta_100`.
    pub const SEASONAL_WEIGHT_OF_FULL_LOAD: f64 = 0.15;

    /// `CombustionEfficiencyCurve.efficiency_at`: the efficiency at a load ratio and a return temperature.
    ///
    /// Both arguments are limited to the two test points; Python's nested `min(max(...))` uses [`py_min`] and
    /// [`py_max`], so a NaN stays a NaN.
    pub fn efficiency_at(&self, load_ratio: f64, return_temperature_in_celsius: f64) -> f64 {
        let full_load_return_in_celsius = Self::RETURN_TEMPERATURE_AT_FULL_LOAD_TEST_IN_CELSIUS;
        let part_load_return_in_celsius = Self::RETURN_TEMPERATURE_AT_PART_LOAD_TEST_IN_CELSIUS;
        let test_return_difference_in_kelvin = full_load_return_in_celsius - part_load_return_in_celsius;
        let limited_load_ratio = py_min(py_max(load_ratio, Self::PART_LOAD_TEST_RATIO), 1.0);
        let limited_return_in_celsius =
            py_min(py_max(return_temperature_in_celsius, part_load_return_in_celsius), full_load_return_in_celsius);
        let load_term = (self.efficiency_at_part_load
            - self.efficiency_at_full_load
            - self.condensing_gain_per_kelvin * test_return_difference_in_kelvin)
            * (1.0 - limited_load_ratio)
            / (1.0 - Self::PART_LOAD_TEST_RATIO);
        let return_term = self.condensing_gain_per_kelvin * (full_load_return_in_celsius - limited_return_in_celsius);
        self.efficiency_at_full_load + load_term + return_term
    }

    /// `CombustionEfficiencyCurve.active_mode_seasonal_efficiency`: `0.85 eta_30 + 0.15 eta_100`.
    pub fn active_mode_seasonal_efficiency(&self) -> f64 {
        Self::SEASONAL_WEIGHT_OF_PART_LOAD * self.efficiency_at_part_load
            + Self::SEASONAL_WEIGHT_OF_FULL_LOAD * self.efficiency_at_full_load
    }

    /// `CombustionEfficiencyCurve.highest_efficiency`: the highest of the curve's four domain corners.
    pub fn highest_efficiency(&self) -> f64 {
        let part_load_ratio = Self::PART_LOAD_TEST_RATIO;
        let corners = [
            (part_load_ratio, Self::RETURN_TEMPERATURE_AT_PART_LOAD_TEST_IN_CELSIUS),
            (part_load_ratio, Self::RETURN_TEMPERATURE_AT_FULL_LOAD_TEST_IN_CELSIUS),
            (1.0, Self::RETURN_TEMPERATURE_AT_PART_LOAD_TEST_IN_CELSIUS),
            (1.0, Self::RETURN_TEMPERATURE_AT_FULL_LOAD_TEST_IN_CELSIUS),
        ];
        let mut highest = self.efficiency_at(corners[0].0, corners[0].1);
        for (load_ratio, return_in_celsius) in corners.iter().skip(1) {
            highest = py_max(highest, self.efficiency_at(*load_ratio, *return_in_celsius));
        }
        highest
    }

    /// `CombustionEfficiencyCurve.scaled`: multiply both test points and the condensing gain by one factor.
    pub fn scaled(&self, factor: f64) -> Self {
        Self {
            efficiency_at_full_load: self.efficiency_at_full_load * factor,
            efficiency_at_part_load: self.efficiency_at_part_load * factor,
            condensing_gain_per_kelvin: self.condensing_gain_per_kelvin * factor,
        }
    }
}

/// `BoilerEfficiencySources.curve`'s keyword-only arguments, also used by its unscaled and ceiling calculations.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CurveRequest {
    /// `energy_carrier`: the fuel burnt.
    pub energy_carrier: LoadTypes,
    /// `boiler_type`: condensing or conventional.
    pub boiler_type: BoilerType,
    /// `installation_year`: the year installed, or `None` for a current boiler.
    pub installation_year: Option<i64>,
    /// `maximal_power_in_watt`: the maximal burner power on the curve basis, in W.
    pub maximal_power_in_watt: f64,
    /// `seasonal_efficiency`: a stated `eta_s` on the GCV, or `None`.
    pub seasonal_efficiency: Option<f64>,
}

/// `BoilerEfficiencySources`: the sourced test points and the factors that put them on a boiler's own basis.
pub struct BoilerEfficiencySources;

impl BoilerEfficiencySources {
    /// `CONDENSING_GAS_GAIN_ON_GROSS_BASIS_PER_KELVIN`: gas's `g` on the GCV, per K.
    pub const CONDENSING_GAS_GAIN_ON_GROSS_BASIS_PER_KELVIN: f64 = 0.0030;
    /// `CONDENSING_OIL_GAIN_ON_GROSS_BASIS_PER_KELVIN`: oil's `g` on the GCV, per K.
    pub const CONDENSING_OIL_GAIN_ON_GROSS_BASIS_PER_KELVIN: f64 = 0.0020;
    /// `VITODENS_200W_B2HF_11`: a current condensing gas boiler's fiche, GCV.
    pub const VITODENS_200W_B2HF_11: EfficiencyTestPoints = EfficiencyTestPoints {
        efficiency_at_full_load: 0.877,
        efficiency_at_part_load: 0.978,
        calorific_basis: CalorificBasis::Gross,
        condensing_gain_on_gross_basis_per_kelvin: Self::CONDENSING_GAS_GAIN_ON_GROSS_BASIS_PER_KELVIN,
        follows_size_law: false,
    };
    /// `LOGANO_PLUS_GB125_22`: a current condensing oil boiler's fiche, GCV.
    pub const LOGANO_PLUS_GB125_22: EfficiencyTestPoints = EfficiencyTestPoints {
        efficiency_at_full_load: 0.910,
        efficiency_at_part_load: 0.975,
        calorific_basis: CalorificBasis::Gross,
        condensing_gain_on_gross_basis_per_kelvin: Self::CONDENSING_OIL_GAIN_ON_GROSS_BASIS_PER_KELVIN,
        follows_size_law: false,
    };
    /// `LOGANO_G125_21`: a current conventional low-temperature boiler, NCV.
    pub const LOGANO_G125_21: EfficiencyTestPoints = EfficiencyTestPoints {
        efficiency_at_full_load: 0.937,
        efficiency_at_part_load: 0.960,
        calorific_basis: CalorificBasis::Net,
        condensing_gain_on_gross_basis_per_kelvin: 0.0,
        follows_size_law: false,
    };
    /// `FROELING_PE1_PELLET_15`: a pellet boiler's product data, GCV.
    pub const FROELING_PE1_PELLET_15: EfficiencyTestPoints = EfficiencyTestPoints {
        efficiency_at_full_load: 0.878,
        efficiency_at_part_load: 0.845,
        calorific_basis: CalorificBasis::Gross,
        condensing_gain_on_gross_basis_per_kelvin: 0.0,
        follows_size_law: false,
    };
    /// `HARGASSNER_ECO_HK_20`: a wood-chip boiler's product data, NCV.
    pub const HARGASSNER_ECO_HK_20: EfficiencyTestPoints = EfficiencyTestPoints {
        efficiency_at_full_load: 0.939,
        efficiency_at_part_load: 0.914,
        calorific_basis: CalorificBasis::Net,
        condensing_gain_on_gross_basis_per_kelvin: 0.0,
        follows_size_law: false,
    };
    /// `IWU_GAS_CONDENSING_1980S`: IWU 2002's 1980s gas condensing row, NCV, at 20 kW.
    pub const IWU_GAS_CONDENSING_1980S: EfficiencyTestPoints = EfficiencyTestPoints {
        efficiency_at_full_load: 0.89,
        efficiency_at_part_load: 0.97,
        calorific_basis: CalorificBasis::Net,
        condensing_gain_on_gross_basis_per_kelvin: Self::CONDENSING_GAS_GAIN_ON_GROSS_BASIS_PER_KELVIN,
        follows_size_law: true,
    };
    /// `IWU_GAS_CONDENSING_1990S`: IWU 2002's 1990s gas condensing row, NCV, at 20 kW.
    pub const IWU_GAS_CONDENSING_1990S: EfficiencyTestPoints = EfficiencyTestPoints {
        efficiency_at_full_load: 0.92,
        efficiency_at_part_load: 1.01,
        calorific_basis: CalorificBasis::Net,
        condensing_gain_on_gross_basis_per_kelvin: Self::CONDENSING_GAS_GAIN_ON_GROSS_BASIS_PER_KELVIN,
        follows_size_law: true,
    };
    /// `IWU_OIL_CONDENSING_1980S`: IWU 2002's 1980s oil condensing row, NCV, at 20 kW.
    pub const IWU_OIL_CONDENSING_1980S: EfficiencyTestPoints = EfficiencyTestPoints {
        efficiency_at_full_load: 0.89,
        efficiency_at_part_load: 0.94,
        calorific_basis: CalorificBasis::Net,
        condensing_gain_on_gross_basis_per_kelvin: Self::CONDENSING_OIL_GAIN_ON_GROSS_BASIS_PER_KELVIN,
        follows_size_law: true,
    };
    /// `IWU_OIL_CONDENSING_1990S`: IWU 2002's 1990s oil condensing row, NCV, at 20 kW.
    pub const IWU_OIL_CONDENSING_1990S: EfficiencyTestPoints = EfficiencyTestPoints {
        efficiency_at_full_load: 0.92,
        efficiency_at_part_load: 0.97,
        calorific_basis: CalorificBasis::Net,
        condensing_gain_on_gross_basis_per_kelvin: Self::CONDENSING_OIL_GAIN_ON_GROSS_BASIS_PER_KELVIN,
        follows_size_law: true,
    };
    /// `IWU_LOW_TEMPERATURE_1980S`: IWU 2002's 1980s low-temperature row, NCV, at 20 kW.
    pub const IWU_LOW_TEMPERATURE_1980S: EfficiencyTestPoints = EfficiencyTestPoints {
        efficiency_at_full_load: 0.89,
        efficiency_at_part_load: 0.88,
        calorific_basis: CalorificBasis::Net,
        condensing_gain_on_gross_basis_per_kelvin: 0.0,
        follows_size_law: true,
    };
    /// `IWU_LOW_TEMPERATURE_1990S`: IWU 2002's 1990s low-temperature row, NCV, at 20 kW.
    pub const IWU_LOW_TEMPERATURE_1990S: EfficiencyTestPoints = EfficiencyTestPoints {
        efficiency_at_full_load: 0.92,
        efficiency_at_part_load: 0.92,
        calorific_basis: CalorificBasis::Net,
        condensing_gain_on_gross_basis_per_kelvin: 0.0,
        follows_size_law: true,
    };
    /// `IWU_GAS_STANDARD_1970S`: IWU 2002's 1970s gas standard row, NCV, at 20 kW.
    pub const IWU_GAS_STANDARD_1970S: EfficiencyTestPoints = EfficiencyTestPoints {
        efficiency_at_full_load: 0.85,
        efficiency_at_part_load: 0.80,
        calorific_basis: CalorificBasis::Net,
        condensing_gain_on_gross_basis_per_kelvin: 0.0,
        follows_size_law: true,
    };
    /// `IWU_OIL_STANDARD_1970S`: IWU 2002's 1970s oil standard row, NCV, at 20 kW.
    pub const IWU_OIL_STANDARD_1970S: EfficiencyTestPoints = EfficiencyTestPoints {
        efficiency_at_full_load: 0.84,
        efficiency_at_part_load: 0.79,
        calorific_basis: CalorificBasis::Net,
        condensing_gain_on_gross_basis_per_kelvin: 0.0,
        follows_size_law: true,
    };
    /// `SIZE_LAW_OFFSET`: IWU 2002 eq. 2-1's constant term.
    pub const SIZE_LAW_OFFSET: f64 = -0.0195;
    /// `SIZE_LAW_SLOPE_PER_DECADE_OF_KILOWATT`: eq. 2-1's coefficient of `lg(P_n / 1 kW)`.
    pub const SIZE_LAW_SLOPE_PER_DECADE_OF_KILOWATT: f64 = 0.015;
    /// `PELLETS_GROSS_OVER_NET`: `18.89 / 17.52`, the A1 test pellets' ratio.
    pub const PELLETS_GROSS_OVER_NET: f64 = 18.89 / 17.52;
    /// `WOOD_CHIPS_GROSS_OVER_NET`: `17000 / 15522`, wood chips at 15 % water content.
    pub const WOOD_CHIPS_GROSS_OVER_NET: f64 = 17000.0 / 15522.0;
    /// `TEMPERATURE_CONTROL_CORRECTION`: the regulations' 3 % subtraction from active-mode efficiency.
    pub const TEMPERATURE_CONTROL_CORRECTION: f64 = 0.03;

    /// `BoilerEfficiencySources.gross_over_net`: a fuel's GCV over its NCV, dimensionless.
    ///
    /// Pellets and wood chips take their own sourced ratios; every other fuel takes `PhysicsConfig`'s two heating
    /// values in Python's `higher / lower` order.
    ///
    /// # Errors
    /// A `ValueError` refusal if `PhysicsConfig` has no row for the carrier.
    pub fn gross_over_net(energy_carrier: LoadTypes) -> Result<f64, Refusal> {
        if energy_carrier == LoadTypes::Pellets {
            return Ok(Self::PELLETS_GROSS_OVER_NET);
        }
        if energy_carrier == LoadTypes::WoodChips {
            return Ok(Self::WOOD_CHIPS_GROSS_OVER_NET);
        }
        let properties = PhysicsConfig::get_properties_for_energy_carrier(energy_carrier)?;
        Ok(properties.higher_heating_value_in_joule_per_m3 / properties.lower_heating_value_in_joule_per_m3)
    }

    /// `BoilerEfficiencySources.curve_basis`: GCV for a condensing boiler of a fuel with both heating values, else NCV.
    ///
    /// # Errors
    /// A `ValueError` refusal if `PhysicsConfig` has no row for the carrier.
    pub fn curve_basis(energy_carrier: LoadTypes, boiler_type: BoilerType) -> Result<CalorificBasis, Refusal> {
        let properties = PhysicsConfig::get_properties_for_energy_carrier(energy_carrier)?;
        let has_gross_value =
            properties.higher_heating_value_in_joule_per_m3 > properties.lower_heating_value_in_joule_per_m3;
        if boiler_type == BoilerType::Condensing && has_gross_value {
            return Ok(CalorificBasis::Gross);
        }
        Ok(CalorificBasis::Net)
    }

    /// `BoilerEfficiencySources.reported_over_curve_basis`: fuel energy on the reported basis over curve-basis energy.
    ///
    /// # Errors
    /// A `ValueError` refusal for a carrier with no calorific basis or no `PhysicsConfig` row, and a
    /// `ZeroDivisionError` refusal for a zero gross-to-net ratio.
    pub fn reported_over_curve_basis(energy_carrier: LoadTypes, boiler_type: BoilerType) -> Result<f64, Refusal> {
        let curve_basis = Self::curve_basis(energy_carrier, boiler_type)?;
        let reported_basis = CalorificBasis::reported_for(energy_carrier)?;
        if curve_basis == reported_basis {
            return Ok(1.0);
        }
        if curve_basis == CalorificBasis::Net {
            return Self::gross_over_net(energy_carrier);
        }
        py_div(1.0, Self::gross_over_net(energy_carrier)?)
    }

    /// `BoilerEfficiencySources.test_points`: the sourced row of a fuel, type and vintage; hydrogen takes gas's row.
    ///
    /// # Errors
    /// A `ValueError` refusal for a fuel the sources do not cover.
    pub fn test_points(
        energy_carrier: LoadTypes,
        boiler_type: BoilerType,
        vintage: BoilerVintage,
    ) -> Result<EfficiencyTestPoints, Refusal> {
        if energy_carrier == LoadTypes::Pellets {
            return Ok(Self::FROELING_PE1_PELLET_15);
        }
        if energy_carrier == LoadTypes::WoodChips {
            return Ok(Self::HARGASSNER_ECO_HK_20);
        }
        if !matches!(energy_carrier, LoadTypes::Gas | LoadTypes::Oil | LoadTypes::GreenHydrogen) {
            return Err(Refusal::value_error(format!(
                concat!(
                    "No sourced combustion efficiency for a boiler burning {}: the sources cover gas, oil, ",
                    "hydrogen (as gas), pellets and wood chips."
                ),
                energy_carrier.python_str()
            )));
        }
        let is_oil = energy_carrier == LoadTypes::Oil;
        match (boiler_type, vintage) {
            (BoilerType::Condensing, BoilerVintage::Current) => {
                Ok(if is_oil { Self::LOGANO_PLUS_GB125_22 } else { Self::VITODENS_200W_B2HF_11 })
            }
            (BoilerType::Condensing, BoilerVintage::Nineties) => {
                Ok(if is_oil { Self::IWU_OIL_CONDENSING_1990S } else { Self::IWU_GAS_CONDENSING_1990S })
            }
            (BoilerType::Condensing, BoilerVintage::Eighties | BoilerVintage::Seventies) => {
                Ok(if is_oil { Self::IWU_OIL_CONDENSING_1980S } else { Self::IWU_GAS_CONDENSING_1980S })
            }
            (BoilerType::Conventional, BoilerVintage::Current) => Ok(Self::LOGANO_G125_21),
            (BoilerType::Conventional, BoilerVintage::Nineties) => Ok(Self::IWU_LOW_TEMPERATURE_1990S),
            (BoilerType::Conventional, BoilerVintage::Eighties) => Ok(Self::IWU_LOW_TEMPERATURE_1980S),
            (BoilerType::Conventional, BoilerVintage::Seventies) => {
                Ok(if is_oil { Self::IWU_OIL_STANDARD_1970S } else { Self::IWU_GAS_STANDARD_1970S })
            }
        }
    }

    /// `BoilerEfficiencySources.require_finite_positive_power`: refuse a power the size law cannot use.
    ///
    /// # Errors
    /// A `ValueError` refusal for a power that is not finite or not above 0 W.
    pub fn require_finite_positive_power(maximal_power_in_watt: f64) -> Result<(), Refusal> {
        if !maximal_power_in_watt.is_finite() || maximal_power_in_watt <= 0.0 {
            return Err(Refusal::value_error(format!(
                concat!(
                    "The boiler's maximal_thermal_power_in_watt must be a finite power above 0 W, got ",
                    "{}: the efficiency's size law and the pump's largest flow need it."
                ),
                py_float_repr(maximal_power_in_watt)
            )));
        }
        Ok(())
    }

    /// `BoilerEfficiencySources.size_correction`: IWU 2002 eq. 2-1's `-0.0195 + 0.015 lg(P_n / 1 kW)`.
    ///
    /// Python's `math.log10` and Rust's `f64::log10` both call the C library's `log10`.
    ///
    /// # Errors
    /// A `ValueError` refusal if the power is not finite or not above 0 W.
    pub fn size_correction(maximal_power_in_watt: f64) -> Result<f64, Refusal> {
        Self::require_finite_positive_power(maximal_power_in_watt)?;
        Ok(Self::SIZE_LAW_OFFSET
            + Self::SIZE_LAW_SLOPE_PER_DECADE_OF_KILOWATT * (maximal_power_in_watt / 1000.0).log10())
    }

    /// `BoilerEfficiencySources.unscaled_curve`: a source row moved to the boiler's size and its curve basis.
    ///
    /// Hydrogen takes gas's row and gas's factors here; the reported-basis factor later uses hydrogen's own ratio.
    ///
    /// # Errors
    /// A `ValueError` refusal for a bad maximal power, a fuel with no sourced row, or a missing `PhysicsConfig` row.
    pub fn unscaled_curve(request: &CurveRequest) -> Result<CombustionEfficiencyCurve, Refusal> {
        let size_correction = Self::size_correction(request.maximal_power_in_watt)?;
        let source_carrier =
            if request.energy_carrier == LoadTypes::GreenHydrogen { LoadTypes::Gas } else { request.energy_carrier };
        let points = Self::test_points(
            source_carrier,
            request.boiler_type,
            BoilerVintage::of_installation_year(request.installation_year),
        )?;
        let mut efficiency_at_full_load = points.efficiency_at_full_load;
        let mut efficiency_at_part_load = points.efficiency_at_part_load;
        if points.follows_size_law {
            efficiency_at_full_load += size_correction;
            efficiency_at_part_load += size_correction;
        }
        let gross_over_net = Self::gross_over_net(source_carrier)?;
        let curve_basis = Self::curve_basis(source_carrier, request.boiler_type)?;
        let mut gain_per_kelvin = points.condensing_gain_on_gross_basis_per_kelvin;
        if curve_basis == CalorificBasis::Net {
            gain_per_kelvin *= gross_over_net;
        }
        if points.calorific_basis == CalorificBasis::Net && curve_basis == CalorificBasis::Gross {
            efficiency_at_full_load /= gross_over_net;
            efficiency_at_part_load /= gross_over_net;
        } else if points.calorific_basis == CalorificBasis::Gross && curve_basis == CalorificBasis::Net {
            efficiency_at_full_load *= gross_over_net;
            efficiency_at_part_load *= gross_over_net;
        }
        Ok(CombustionEfficiencyCurve {
            efficiency_at_full_load,
            efficiency_at_part_load,
            condensing_gain_per_kelvin: gain_per_kelvin,
        })
    }

    /// `BoilerEfficiencySources.gross_to_curve_basis_factor`: `eta_curve_basis / eta_GCV`.
    ///
    /// # Errors
    /// A `ValueError` refusal if the fuel's row or properties are missing.
    pub fn gross_to_curve_basis_factor(energy_carrier: LoadTypes, boiler_type: BoilerType) -> Result<f64, Refusal> {
        let source_carrier = if energy_carrier == LoadTypes::GreenHydrogen { LoadTypes::Gas } else { energy_carrier };
        if Self::curve_basis(source_carrier, boiler_type)? == CalorificBasis::Net {
            return Self::gross_over_net(source_carrier);
        }
        Ok(1.0)
    }

    /// `BoilerEfficiencySources.highest_seasonal_efficiency`: `eta_son / (H k) - 0.03`.
    ///
    /// # Errors
    /// A `ValueError` refusal for a bad maximal power or a missing fuel row, and a `ZeroDivisionError` refusal where
    /// Python divides by a zero highest efficiency or factor.
    pub fn highest_seasonal_efficiency(request: &CurveRequest) -> Result<f64, Refusal> {
        let unscaled = Self::unscaled_curve(request)?;
        let gross_to_curve_basis = Self::gross_to_curve_basis_factor(request.energy_carrier, request.boiler_type)?;
        Ok(py_div(unscaled.active_mode_seasonal_efficiency(), unscaled.highest_efficiency() * gross_to_curve_basis)?
            - Self::TEMPERATURE_CONTROL_CORRECTION)
    }

    /// `BoilerEfficiencySources.curve`: the unscaled curve, or one scaled to a stated seasonal efficiency.
    ///
    /// # Errors
    /// A `ValueError` refusal for a bad maximal power, a fuel with no sourced row, or a seasonal efficiency above the
    /// boiler's ceiling; a `ZeroDivisionError` refusal for a zero active-mode seasonal efficiency.
    pub fn curve(request: &CurveRequest) -> Result<CombustionEfficiencyCurve, Refusal> {
        let unscaled = Self::unscaled_curve(request)?;
        let Some(seasonal_efficiency) = request.seasonal_efficiency else {
            return Ok(unscaled);
        };
        let gross_to_curve_basis = Self::gross_to_curve_basis_factor(request.energy_carrier, request.boiler_type)?;
        let highest_seasonal_efficiency = Self::highest_seasonal_efficiency(request)?;
        if seasonal_efficiency > highest_seasonal_efficiency {
            let basis = Self::curve_basis(request.energy_carrier, request.boiler_type)?;
            return Err(refuse_seasonal_efficiency_above_ceiling(
                request,
                seasonal_efficiency,
                highest_seasonal_efficiency,
                basis,
            ));
        }
        let target_on_curve_basis = (seasonal_efficiency + Self::TEMPERATURE_CONTROL_CORRECTION) * gross_to_curve_basis;
        Ok(unscaled.scaled(py_div(target_on_curve_basis, unscaled.active_mode_seasonal_efficiency())?))
    }
}

/// `EnergyPort.carrier_of_fuel`: refuse a carrier the energy balance cannot name, before `build` reads its curve.
///
/// # Errors
/// A `ValueError` refusal for every carrier outside `EnergyPort.FUEL_CARRIERS`, with Python's enum `repr`.
fn refuse_a_carrier_without_energy_balance(energy_carrier: LoadTypes) -> Result<(), Refusal> {
    if matches!(
        energy_carrier,
        LoadTypes::Gas
            | LoadTypes::Oil
            | LoadTypes::Pellets
            | LoadTypes::WoodChips
            | LoadTypes::GreenHydrogen
            | LoadTypes::Diesel
            | LoadTypes::DistrictHeating
            | LoadTypes::Electricity
    ) {
        return Ok(());
    }
    Err(Refusal::value_error(format!("{} is not a fuel with an energy-balance carrier.", energy_carrier.python_repr())))
}

/// `BoilerEfficiencySources.curve`'s refusal of a stated seasonal efficiency above the boiler's own ceiling.
fn refuse_seasonal_efficiency_above_ceiling(
    request: &CurveRequest,
    seasonal_efficiency: f64,
    highest_seasonal_efficiency: f64,
    curve_basis: CalorificBasis,
) -> Refusal {
    let on_net_basis = curve_basis == CalorificBasis::Net;
    let basis = if on_net_basis { "net" } else { "gross" };
    let year = match request.installation_year {
        Some(year) => format!("installed in {year}"),
        None => "a current one".to_string(),
    };
    let hint = if on_net_basis {
        "the boiler's efficiency curve is stated on the net calorific value, on which a boiler that does not \
         condense cannot exceed 1: its heat would exceed the fuel it burns"
    } else {
        "the stated value must be the Ecodesign seasonal space heating efficiency eta_s of the energy label, on the \
         gross calorific value"
    };
    Refusal::value_error(format!(
        concat!(
            "A seasonal efficiency of {} is above {}, the ",
            "highest a {} {} boiler of {} W ",
            "({}) can take: it would scale the boiler's curve above 1 on the {} calorific value; ",
            "{}."
        ),
        py_float_repr(seasonal_efficiency),
        python_fixed4(highest_seasonal_efficiency),
        request.boiler_type.python_value(),
        request.energy_carrier.python_value(),
        python_g(request.maximal_power_in_watt),
        year,
        basis,
        hint
    ))
}

/// `BurnerModulation.on_reported_basis`'s keyword-only arguments.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct BurnerRequest {
    /// `minimal_power_in_watt`: the configured minimum on the curve basis, in W.
    pub minimal_power_in_watt: f64,
    /// `maximal_power_in_watt`: the configured maximum on the curve basis, in W.
    pub maximal_power_in_watt: f64,
    /// `curve_on_curve_basis`: the boiler's efficiency curve on the curve basis.
    pub curve_on_curve_basis: CombustionEfficiencyCurve,
    /// `reported_over_curve_basis`: `k`, fuel energy on the reported basis over curve-basis energy.
    pub reported_over_curve_basis: f64,
}

/// `BurnerModulation`: the burner's power band and its efficiency curve on the fuel's reported basis.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct BurnerModulation {
    /// `minimal_power_in_watt`: the lowest power the burner modulates down to, in W.
    pub minimal_power_in_watt: f64,
    /// `maximal_power_in_watt`: the highest power the burner reaches, in W.
    pub maximal_power_in_watt: f64,
    /// `efficiency_curve`: the combustion efficiency over load and return, on the reported basis.
    pub efficiency_curve: CombustionEfficiencyCurve,
}

impl BurnerModulation {
    /// `BurnerModulation.on_reported_basis`: both powers times `k`, the curve scaled by `1 / k`.
    ///
    /// # Errors
    /// A `ZeroDivisionError` refusal if `k` is zero.
    pub fn on_reported_basis(request: &BurnerRequest) -> Result<Self, Refusal> {
        Ok(Self {
            minimal_power_in_watt: request.minimal_power_in_watt * request.reported_over_curve_basis,
            maximal_power_in_watt: request.maximal_power_in_watt * request.reported_over_curve_basis,
            efficiency_curve: request.curve_on_curve_basis.scaled(py_div(1.0, request.reported_over_curve_basis)?),
        })
    }

    /// `BurnerModulation.commanded_power_in_watt`: the signal's share of the maximum, at least the minimum.
    pub fn commanded_power_in_watt(&self, control_signal: f64) -> f64 {
        let requested_power_in_watt = control_signal * self.maximal_power_in_watt;
        if requested_power_in_watt < self.minimal_power_in_watt {
            return self.minimal_power_in_watt;
        }
        requested_power_in_watt
    }

    /// `BurnerModulation.efficiency_at`: the curve at the burner power's load ratio and the circuit's return.
    ///
    /// # Errors
    /// A `ZeroDivisionError` refusal if the maximal power is zero.
    pub fn efficiency_at(&self, burner_power_in_watt: f64, return_temperature_in_celsius: f64) -> Result<f64, Refusal> {
        Ok(self
            .efficiency_curve
            .efficiency_at(py_div(burner_power_in_watt, self.maximal_power_in_watt)?, return_temperature_in_celsius))
    }

    /// `BurnerModulation.heat_power_in_watt`: the burner power times its efficiency there.
    ///
    /// # Errors
    /// A `ZeroDivisionError` refusal if the maximal power is zero.
    pub fn heat_power_in_watt(
        &self,
        burner_power_in_watt: f64,
        return_temperature_in_celsius: f64,
    ) -> Result<f64, Refusal> {
        Ok(burner_power_in_watt * self.efficiency_at(burner_power_in_watt, return_temperature_in_celsius)?)
    }
}

/// `BoilerFiring`: what one firing circuit burns, and the flow, supply and heat its circuit publishes.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct BoilerFiring {
    /// `fuel_power_in_watt`: the fuel power the burner burns, in W.
    pub fuel_power_in_watt: f64,
    /// `stream`: the circuit's mass flow, supply temperature and heat, from `hisim_hydronics::engine::FluidStream`.
    pub stream: FluidStream,
}

/// `BurnerState`: whether the burner is lit, and for how long it has been lit or out, at a step's end.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct BurnerState {
    /// `is_lit`: whether the burner burnt fuel in the step.
    pub is_lit: bool,
    /// `seconds_in_state`: how long the burner has been in that state, in s.
    pub seconds_in_state: f64,
}

impl StateRecord for BurnerState {
    const FIELDS: &'static [(&'static str, Kind)] = &[("is_lit", Kind::Bool), ("seconds_in_state", Kind::Float)];

    /// Append the two fields under one of the two burner-state prefixes.
    fn push_entries(&self, prefix: &str, entries: &mut Vec<(String, StateValue)>) {
        entries.push((format!("{prefix}is_lit"), StateValue::Bool(self.is_lit)));
        entries.push((format!("{prefix}seconds_in_state"), StateValue::Float(self.seconds_in_state)));
    }

    /// Set one field by its name, with Python's kind for each field; `Ok(false)` for another name.
    ///
    /// # Errors
    /// A `ValueError` refusal if the value does not fit the field's kind.
    fn set_field(&mut self, name: &str, value: &StateValue, path: &str) -> Result<bool, Refusal> {
        match name {
            "is_lit" => self.is_lit = <bool as StateField>::from_state_value(value, path)?,
            "seconds_in_state" => {
                self.seconds_in_state = <f64 as StateField>::from_state_value(value, path)?;
            }
            _ => return Ok(false),
        }
        Ok(true)
    }
}

impl BurnerState {
    /// `BurnerState.at_start`: the burner out since an infinitely long time, so it may light at once.
    pub fn at_start() -> Self {
        Self { is_lit: false, seconds_in_state: f64::INFINITY }
    }

    /// `BurnerState.after_step`: add the step to a state held, or start counting again from the step.
    pub fn after_step(&self, is_lit: bool, seconds_per_timestep: i64) -> Self {
        let seconds = seconds_per_timestep as f64;
        if is_lit == self.is_lit {
            return Self { is_lit, seconds_in_state: self.seconds_in_state + seconds };
        }
        Self { is_lit, seconds_in_state: seconds }
    }
}

/// `BurnerTimes`: a burner's minimum firing time and minimum pause, in s.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct BurnerTimes {
    /// `minimum_firing_time_in_seconds`: the shortest time the burner burns once lit, in s.
    pub minimum_firing_time_in_seconds: f64,
    /// `minimum_pause_in_seconds`: the shortest time the burner stays out once it went out, in s.
    pub minimum_pause_in_seconds: f64,
}

impl BurnerTimes {
    /// `PELLET_MINIMUM_FIRING_TIME_IN_SECONDS`: 30 minutes.
    pub const PELLET_MINIMUM_FIRING_TIME_IN_SECONDS: f64 = 30.0 * 60.0;
    /// `PELLET_MINIMUM_PAUSE_IN_SECONDS`: 15 minutes.
    pub const PELLET_MINIMUM_PAUSE_IN_SECONDS: f64 = 15.0 * 60.0;
    /// `WOOD_CHIP_MINIMUM_FIRING_TIME_IN_SECONDS`: 60 minutes.
    pub const WOOD_CHIP_MINIMUM_FIRING_TIME_IN_SECONDS: f64 = 60.0 * 60.0;
    /// `WOOD_CHIP_MINIMUM_PAUSE_IN_SECONDS`: 30 minutes.
    pub const WOOD_CHIP_MINIMUM_PAUSE_IN_SECONDS: f64 = 30.0 * 60.0;

    /// `BurnerTimes.of_fuel`: pellets and wood chips keep minimum times; every other fuel has none.
    pub fn of_fuel(energy_carrier: LoadTypes) -> Self {
        if energy_carrier == LoadTypes::Pellets {
            return Self {
                minimum_firing_time_in_seconds: Self::PELLET_MINIMUM_FIRING_TIME_IN_SECONDS,
                minimum_pause_in_seconds: Self::PELLET_MINIMUM_PAUSE_IN_SECONDS,
            };
        }
        if energy_carrier == LoadTypes::WoodChips {
            return Self {
                minimum_firing_time_in_seconds: Self::WOOD_CHIP_MINIMUM_FIRING_TIME_IN_SECONDS,
                minimum_pause_in_seconds: Self::WOOD_CHIP_MINIMUM_PAUSE_IN_SECONDS,
            };
        }
        Self { minimum_firing_time_in_seconds: 0.0, minimum_pause_in_seconds: 0.0 }
    }

    /// `BurnerTimes.whole_steps`: `math.floor(seconds / seconds_per_timestep)`.
    ///
    /// # Errors
    /// A `ZeroDivisionError` refusal for a zero step length.
    pub fn whole_steps(seconds: f64, seconds_per_timestep: f64) -> Result<f64, Refusal> {
        Ok(py_floor(py_div(seconds, seconds_per_timestep)?))
    }

    /// `BurnerTimes.whole_steps_in_seconds`: a minimum time rounded down to whole timesteps, in s.
    ///
    /// # Errors
    /// A `ZeroDivisionError` refusal for a zero step length.
    pub fn whole_steps_in_seconds(seconds: f64, seconds_per_timestep: f64) -> Result<f64, Refusal> {
        Ok(Self::whole_steps(seconds, seconds_per_timestep)? * seconds_per_timestep)
    }

    /// `BurnerTimes.burner_is_lit`: as asked, unless a minimum firing time holds it lit or a pause holds it out.
    ///
    /// # Errors
    /// A `ZeroDivisionError` refusal for a zero step length.
    pub fn burner_is_lit(
        &self,
        asked_to_burn: bool,
        committed: &BurnerState,
        seconds_per_timestep: i64,
    ) -> Result<bool, Refusal> {
        let seconds = seconds_per_timestep as f64;
        if committed.is_lit
            && committed.seconds_in_state < Self::whole_steps_in_seconds(self.minimum_firing_time_in_seconds, seconds)?
        {
            return Ok(true);
        }
        if !committed.is_lit
            && committed.seconds_in_state < Self::whole_steps_in_seconds(self.minimum_pause_in_seconds, seconds)?
        {
            return Ok(false);
        }
        Ok(asked_to_burn)
    }
}

/// `GenericBoilerConfig`: the realized configuration fields the component's construction and step read.
#[derive(Debug, Clone, PartialEq)]
pub struct GenericBoilerConfig {
    /// `energy_carrier`: the fuel burnt.
    pub energy_carrier: LoadTypes,
    /// `boiler_type`: condensing or conventional.
    pub boiler_type: BoilerType,
    /// `minimal_thermal_power_in_watt`: the burner's minimum on the curve basis, in W.
    pub minimal_thermal_power_in_watt: f64,
    /// `maximal_thermal_power_in_watt`: the burner's maximum on the curve basis, in W.
    pub maximal_thermal_power_in_watt: f64,
    /// `seasonal_efficiency`: a stated `eta_s` on the GCV, or `None`.
    pub seasonal_efficiency: Option<f64>,
    /// `installation_year`: the year installed, or `None` for a current boiler.
    pub installation_year: Option<i64>,
    /// `maximal_flow_temperature_in_celsius`: the highest supply the boiler delivers, in °C.
    pub maximal_flow_temperature_in_celsius: f64,
    /// `minimal_lift_at_maximal_power_in_kelvin`: the pump's smallest full-power lift, in K.
    pub minimal_lift_at_maximal_power_in_kelvin: f64,
    /// `pumps_space_heating_loop`: whether the boiler pumps its space-heating loop.
    pub pumps_space_heating_loop: bool,
}

impl GenericBoilerConfig {
    /// Read the realized fields in the dataclass's order, each as the type it declares.
    ///
    /// # Errors
    /// A `ValueError` refusal for a missing or mistyped field, or an enum spelling that names no member.
    pub fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        Ok(Self {
            energy_carrier: fields.wire_enum::<LoadTypes>("energy_carrier")?,
            boiler_type: fields.wire_enum::<BoilerType>("boiler_type")?,
            minimal_thermal_power_in_watt: fields.f64_or_nan("minimal_thermal_power_in_watt")?,
            maximal_thermal_power_in_watt: fields.f64_or_nan("maximal_thermal_power_in_watt")?,
            seasonal_efficiency: fields.optional_f64("seasonal_efficiency")?,
            installation_year: optional_i64(fields, "installation_year")?,
            maximal_flow_temperature_in_celsius: fields.f64_or_nan("maximal_flow_temperature_in_celsius")?,
            minimal_lift_at_maximal_power_in_kelvin: fields.f64_or_nan("minimal_lift_at_maximal_power_in_kelvin")?,
            pumps_space_heating_loop: fields.bool("pumps_space_heating_loop")?,
        })
    }
}

/// An `Optional[int]` configuration field; `Fields` has no reader for a nullable integer.
///
/// # Errors
/// A `ValueError` refusal if the value is neither `null` nor an integral number.
fn optional_i64(fields: &Fields, key: &str) -> Result<Option<i64>, Refusal> {
    match fields.value(key)? {
        Value::Null => Ok(None),
        _ => fields.i64(key).map(Some),
    }
}

/// What `GenericBoiler.build` derives from its realized configuration and the run's parameters.
#[derive(Debug, Clone, PartialEq)]
pub struct GenericBoilerConstruction {
    /// `self.efficiency_curve`: the curve on the boiler's curve basis.
    pub efficiency_curve: CombustionEfficiencyCurve,
    /// `self.burner`: the band and curve on the fuel's reported basis.
    pub burner: BurnerModulation,
    /// `self.pump`: the circulation pump sized from the maximal heat over the minimal lift.
    pub pump: ControllerLiftPump,
    /// `self.burner_times`: the fuel's minimum firing time and pause.
    pub burner_times: BurnerTimes,
    /// `self.maximal_flow_temperature_in_celsius`: the highest supply the boiler delivers, in °C.
    pub maximal_flow_temperature_in_celsius: f64,
    /// `self.space_heating_loop.pumps`: whether the boiler pumps its space-heating loop.
    pub pumps_space_heating_loop: bool,
    /// `my_simulation_parameters.seconds_per_timestep`: the step length, in s.
    pub seconds_per_timestep: i64,
    /// `committed_burner_state` as the saved one and `burner_state` as the current one.
    pub state: Memento<BurnerState>,
}

impl GenericBoilerConstruction {
    /// `GenericBoiler.build`: curve, burner, pump, burner times and the minimum-power refusal, in Python's order.
    ///
    /// The warnings about minimum times shorter than one step and the report's fuel constants have no effect on the
    /// component's step, so they are not derived here. `i_prepare_simulation` is Python's `pass`.
    ///
    /// # Errors
    /// A `ValueError` refusal for an unsourced fuel, a bad maximal power, a seasonal efficiency above the boiler's
    /// ceiling, a held burner without a minimal power, or a pump Python cannot size.
    pub fn from_config(
        config: &GenericBoilerConfig,
        parameters: &SimulationParameters,
        component_name: &str,
    ) -> Result<Self, Refusal> {
        refuse_a_carrier_without_energy_balance(config.energy_carrier)?;
        let efficiency_curve = BoilerEfficiencySources::curve(&CurveRequest {
            energy_carrier: config.energy_carrier,
            boiler_type: config.boiler_type,
            installation_year: config.installation_year,
            maximal_power_in_watt: config.maximal_thermal_power_in_watt,
            seasonal_efficiency: config.seasonal_efficiency,
        })?;
        let reported_over_curve_basis =
            BoilerEfficiencySources::reported_over_curve_basis(config.energy_carrier, config.boiler_type)?;
        let burner = BurnerModulation::on_reported_basis(&BurnerRequest {
            minimal_power_in_watt: config.minimal_thermal_power_in_watt,
            maximal_power_in_watt: config.maximal_thermal_power_in_watt,
            curve_on_curve_basis: efficiency_curve,
            reported_over_curve_basis,
        })?;
        let pump = ControllerLiftPump::sized_for(&PumpSizingRequest {
            maximal_heat_power_in_watt: config.maximal_thermal_power_in_watt * efficiency_curve.efficiency_at_full_load,
            minimal_lift_at_maximal_heat_in_kelvin: config.minimal_lift_at_maximal_power_in_kelvin,
        })?;
        let burner_times = BurnerTimes::of_fuel(config.energy_carrier);
        if config.minimal_thermal_power_in_watt <= 0.0 && 0.0 < burner_times.minimum_firing_time_in_seconds {
            return Err(Refusal::value_error(format!(
                concat!(
                    "{}: a {} burner keeps a minimum firing time and burns at least its minimal power while it ",
                    "is held lit, so its minimal_thermal_power_in_watt must be above 0, not {}."
                ),
                component_name,
                config.energy_carrier.python_value(),
                py_float_repr(config.minimal_thermal_power_in_watt)
            )));
        }
        Ok(Self {
            efficiency_curve,
            burner,
            pump,
            burner_times,
            maximal_flow_temperature_in_celsius: config.maximal_flow_temperature_in_celsius,
            pumps_space_heating_loop: config.pumps_space_heating_loop,
            seconds_per_timestep: parameters.seconds_per_timestep,
            state: Memento::from_initial_state(BurnerState::at_start()),
        })
    }
}

/// Which of the boiler's two water circuits the controller's mode names.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FiredCircuit {
    /// `self.space_heating_circuit`.
    SpaceHeating,
    /// `self.hot_water_circuit`.
    HotWater,
}

/// The two circuits' firings of one step, keyed like Python's `firings` dictionary.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Firings {
    /// The hot-water circuit's firing, or `None` while it idles.
    pub hot_water: Option<BoilerFiring>,
    /// The space-heating circuit's firing, or `None` while it idles.
    pub space_heating: Option<BoilerFiring>,
}

impl Firings {
    /// `firings = {}` at the start of `i_simulate`.
    pub fn empty() -> Self {
        Self { hot_water: None, space_heating: None }
    }

    /// `firings[circuit_name] = firing`.
    pub fn set(&mut self, circuit: FiredCircuit, firing: BoilerFiring) {
        match circuit {
            FiredCircuit::HotWater => self.hot_water = Some(firing),
            FiredCircuit::SpaceHeating => self.space_heating = Some(firing),
        }
    }

    /// `any(firing.fuel_power_in_watt > 0 for firing in firings.values())`.
    pub fn any_firing(&self) -> bool {
        self.hot_water.is_some_and(|firing| firing.fuel_power_in_watt > 0.0)
            || self.space_heating.is_some_and(|firing| firing.fuel_power_in_watt > 0.0)
    }
}

/// The two circuits' requested or actual part-load ratios of one step.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Ratios {
    /// The hot-water circuit's ratio.
    pub hot_water: f64,
    /// The space-heating circuit's ratio.
    pub space_heating: f64,
}

impl Ratios {
    /// Both ratios at zero.
    pub fn zeros() -> Self {
        Self { hot_water: 0.0, space_heating: 0.0 }
    }

    /// `requested_ratios[circuit_name] = ratio`.
    pub fn set(&mut self, circuit: FiredCircuit, ratio: f64) {
        match circuit {
            FiredCircuit::HotWater => self.hot_water = ratio,
            FiredCircuit::SpaceHeating => self.space_heating = ratio,
        }
    }
}

/// `GenericBoiler.fired_on_distribution_flow`'s keyword-only arguments.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct DistributionFlowRequest<'a> {
    /// `burner`: the burner's power band and curve.
    pub burner: &'a BurnerModulation,
    /// `control_signal`: the share of the maximal burner power the controller commands.
    pub control_signal: f64,
    /// `mass_flow_in_kg_per_second`: the flow another component pumps, in kg/s.
    pub mass_flow_in_kg_per_second: f64,
    /// `return_temperature_in_celsius`: the circuit's return, in °C.
    pub return_temperature_in_celsius: f64,
    /// `maximal_supply_temperature_in_celsius`: the boiler's supply limit, in °C.
    pub maximal_supply_temperature_in_celsius: f64,
}

/// `GenericBoiler.fired_circuit`'s keyword-only arguments.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct FiredCircuitRequest<'a> {
    /// `burner`: the burner's power band and curve.
    pub burner: &'a BurnerModulation,
    /// `control_signal`: the share of the maximal burner power the controller commands.
    pub control_signal: f64,
    /// `pumped`: the pump's flow and unthrottled supply of this pass.
    pub pumped: PumpOperatingPoint,
    /// `return_temperature_in_celsius`: the circuit's return, in °C.
    pub return_temperature_in_celsius: f64,
    /// `supply_temperature_in_celsius`: the supply after any throttling, in °C.
    pub supply_temperature_in_celsius: f64,
}

/// `GenericBoiler`: its configuration-derived values, step, ports, state and part-load commands.
#[derive(Debug, Clone)]
pub struct GenericBoilerTwin {
    /// What `build` derived from the configuration and the run's parameters.
    pub(crate) construction: GenericBoilerConstruction,
    /// `self.component_name`, the object name of the refusal messages.
    pub(crate) component_name: String,
    /// The component's inputs, bound to their positions.
    inputs: GenericBoilerInputs,
    /// The component's outputs, bound to their positions.
    outputs: GenericBoilerOutputs,
    /// `self.space_heating_circuit`.
    space_heating_circuit: BoilerCircuitChannels,
    /// `self.hot_water_circuit`.
    hot_water_circuit: BoilerCircuitChannels,
    /// `self.dhw_part_load_command`.
    dhw_part_load_command: PartLoadCommand,
    /// `self.space_heating_part_load_command`.
    space_heating_part_load_command: PartLoadCommand,
}

/// The post-processing methods, `Component`'s refusing defaults until the twin ports its class's own (bead
/// 4fhq.37.3).
impl hisim_postprocessing::ComponentKpis for GenericBoilerTwin {}

impl Component for GenericBoilerTwin {
    fn from_handover(handover: &Handover) -> Result<Self, Refusal> {
        let parameters = handover.parameters()?;
        let config = GenericBoilerConfig::from_fields(&handover.config)?;
        let construction = GenericBoilerConstruction::from_config(&config, parameters, &handover.component_name)?;
        let inputs = GenericBoilerInputs::bind(handover)?;
        let outputs = GenericBoilerOutputs::bind(handover)?;
        let space_heating_circuit = BoilerCircuitChannels::space_heating(&inputs, &outputs);
        let hot_water_circuit = BoilerCircuitChannels::hot_water(&inputs, &outputs);
        let dhw_part_load_command = PartLoadCommand {
            requested_ratio: inputs.requested_part_load_ratio_dhw,
            actual_ratio: outputs.actual_part_load_ratio_dhw,
        };
        let space_heating_part_load_command = PartLoadCommand {
            requested_ratio: inputs.requested_part_load_ratio_sh,
            actual_ratio: outputs.actual_part_load_ratio_sh,
        };
        Self::i_prepare_simulation();
        Ok(Self {
            construction,
            component_name: handover.component_name.clone(),
            inputs,
            outputs,
            space_heating_circuit,
            hot_water_circuit,
            dhw_part_load_command,
            space_heating_part_load_command,
        })
    }

    fn simulate(&mut self, _step: Step, inputs: &[f64], outputs: &mut Outputs) -> Result<(), Refusal> {
        let control_signal = self.inputs.control_signal.value(inputs);
        let operating_mode = self.inputs.operating_mode.value(inputs);
        let lift_in_kelvin = self.inputs.temperature_delta.value(inputs);
        if !signal_in_range(control_signal) {
            return Err(Refusal::value_error(format!(
                "Expected a control signal between 0 and 1, not {}",
                py_float_repr(control_signal)
            )));
        }
        let fired = fired_of_mode(operating_mode)?;
        let mut firings = Firings::empty();
        let mut requested_ratios = Ratios::zeros();
        if let Some(circuit) = fired {
            if lift_in_kelvin > 0.0 {
                let (firing, requested_ratio) =
                    self.commanded_firing(inputs, circuit, control_signal, lift_in_kelvin)?;
                firings.set(circuit, firing);
                requested_ratios.set(circuit, requested_ratio);
            }
        }
        if fired == Some(FiredCircuit::HotWater) {
            if let Some((firing, requested_ratio)) = self.space_heating_remainder_firing(inputs)? {
                firings.space_heating = Some(firing);
                requested_ratios.space_heating = requested_ratio;
            }
        }
        let asked_to_burn = firings.any_firing();
        let seconds_per_timestep = self.construction.seconds_per_timestep;
        let committed = self.construction.state.saved;
        let burner_is_lit =
            self.construction.burner_times.burner_is_lit(asked_to_burn, &committed, seconds_per_timestep)?;
        let mut actual_ratios = requested_ratios;
        if burner_is_lit && !asked_to_burn {
            let firing = self.whole_step_firing(inputs, FiredCircuit::SpaceHeating, control_signal, 0.0)?;
            firings = Firings { hot_water: None, space_heating: Some(firing) };
            actual_ratios = Ratios { hot_water: 0.0, space_heating: 1.0 };
        } else if asked_to_burn && !burner_is_lit {
            firings = Firings::empty();
            actual_ratios = Ratios::zeros();
        }
        self.construction.state.current = committed.after_step(firings.any_firing(), seconds_per_timestep);
        self.dhw_part_load_command.publish_actual_ratio(outputs, actual_ratios.hot_water, &self.component_name)?;
        self.space_heating_part_load_command.publish_actual_ratio(
            outputs,
            actual_ratios.space_heating,
            &self.component_name,
        )?;
        self.publish_firings(inputs, outputs, firings.space_heating, firings.hot_water)
    }

    fn save_state(&mut self) {
        self.construction.state.save();
    }

    fn restore_state(&mut self) {
        self.construction.state.restore();
    }

    fn get_state(&self) -> Vec<(String, StateValue)> {
        let mut entries = Vec::with_capacity(4);
        self.construction.state.saved.push_entries(COMMITTED_BURNER_STATE_PREFIX, &mut entries);
        self.construction.state.current.push_entries(BURNER_STATE_PREFIX, &mut entries);
        entries
    }

    fn set_state(&mut self, path: &str, value: &StateValue) -> Result<(), Refusal> {
        if let Some(name) = path.strip_prefix(COMMITTED_BURNER_STATE_PREFIX) {
            self.construction.state.saved.set_field(name, value, path)?;
        } else if let Some(name) = path.strip_prefix(BURNER_STATE_PREFIX) {
            self.construction.state.current.set_field(name, value, path)?;
        }
        Ok(())
    }
}

impl GenericBoilerTwin {
    /// `GenericBoiler.i_prepare_simulation`: `pass`; `build()` is the whole preparation.
    fn i_prepare_simulation() {}

    /// `GenericBoiler.commanded_firing`: a circuit's whole-step firing at its requested ratio.
    ///
    /// # Errors
    /// A refusal from the whole-step firing, from a wired ratio outside [0, 1], or from a stream at a bad ratio.
    pub fn commanded_firing(
        &self,
        inputs: &[f64],
        fired: FiredCircuit,
        control_signal: f64,
        lift_in_kelvin: f64,
    ) -> Result<(BoilerFiring, f64), Refusal> {
        let firing = self.whole_step_firing(inputs, fired, control_signal, lift_in_kelvin)?;
        let return_temperature_in_celsius = self.return_temperature(inputs, fired);
        let command = self.part_load_command(fired);
        let requested_ratio = command.requested_ratio(inputs, &self.component_name)?;
        if fired == FiredCircuit::SpaceHeating && !self.construction.pumps_space_heating_loop {
            let firing =
                Self::part_loaded_firing_on_distribution_flow(firing, requested_ratio, return_temperature_in_celsius);
            return Ok((firing, requested_ratio));
        }
        let part_loaded = BoilerFiring {
            fuel_power_in_watt: requested_ratio * firing.fuel_power_in_watt,
            stream: fluid_stream_at_part_load(firing.stream, requested_ratio, return_temperature_in_celsius)?,
        };
        Ok((part_loaded, requested_ratio))
    }

    /// `GenericBoiler.whole_step_firing`: the fuel, heat, flow and supply of a circuit burning the whole step.
    ///
    /// # Errors
    /// A refusal from the pump, a hot-water set temperature above the boiler's maximum, or a zero float divisor.
    pub fn whole_step_firing(
        &self,
        inputs: &[f64],
        fired: FiredCircuit,
        control_signal: f64,
        lift_in_kelvin: f64,
    ) -> Result<BoilerFiring, Refusal> {
        let commanded_power_in_watt = self.construction.burner.commanded_power_in_watt(control_signal);
        let return_temperature_in_celsius = self.return_temperature(inputs, fired);
        if fired == FiredCircuit::SpaceHeating && !self.construction.pumps_space_heating_loop {
            return Self::fired_on_distribution_flow(&DistributionFlowRequest {
                burner: &self.construction.burner,
                control_signal,
                mass_flow_in_kg_per_second: self.inputs.water_input_mass_flow_sh.value(inputs),
                return_temperature_in_celsius,
                maximal_supply_temperature_in_celsius: self.construction.maximal_flow_temperature_in_celsius,
            });
        }
        let pumped = self.construction.pump.operating_point(&OperatingPointRequest {
            heat_power_in_watt: self
                .construction
                .burner
                .heat_power_in_watt(commanded_power_in_watt, return_temperature_in_celsius)?,
            return_temperature_in_celsius,
            lift_to_supply_set_temperature_in_kelvin: lift_in_kelvin,
        })?;
        let supply_temperature_in_celsius = if fired == FiredCircuit::HotWater {
            capped_hot_water_supply_temperature_c(
                pumped.supply_temperature_in_celsius,
                return_temperature_in_celsius,
                self.construction.maximal_flow_temperature_in_celsius,
                self.inputs.supply_temperature_set_for_dhw_in_celsius.value(inputs),
            )?
        } else {
            throttled_supply_temperature_c(
                pumped.supply_temperature_in_celsius,
                return_temperature_in_celsius,
                self.construction.maximal_flow_temperature_in_celsius,
            )
        };
        Self::fired_circuit(&FiredCircuitRequest {
            burner: &self.construction.burner,
            control_signal,
            pumped,
            return_temperature_in_celsius,
            supply_temperature_in_celsius,
        })
    }

    /// `GenericBoiler.fired_on_distribution_flow`: fire on a flow another component pumps, not on a lift.
    ///
    /// # Errors
    /// A `NegativeMassFlowError` refusal for a negative flow, or a `ZeroDivisionError` refusal for a zero divisor.
    pub fn fired_on_distribution_flow(request: &DistributionFlowRequest<'_>) -> Result<BoilerFiring, Refusal> {
        let mass_flow = request.mass_flow_in_kg_per_second;
        let return_temperature = request.return_temperature_in_celsius;
        if mass_flow <= 0.0 {
            return Ok(BoilerFiring { fuel_power_in_watt: 0.0, stream: (mass_flow, return_temperature, 0.0) });
        }
        let commanded_power_in_watt = request.burner.commanded_power_in_watt(request.control_signal);
        let rise_in_kelvin = py_div(
            request.burner.heat_power_in_watt(commanded_power_in_watt, return_temperature)?,
            WATER_SPECIFIC_HEAT_J_PER_KG_K * mass_flow,
        )?;
        let unthrottled_supply_in_celsius = return_temperature + rise_in_kelvin;
        let supply_temperature_in_celsius = throttled_supply_temperature_c(
            unthrottled_supply_in_celsius,
            return_temperature,
            request.maximal_supply_temperature_in_celsius,
        );
        let stream = fluid_stream_carrying(mass_flow, supply_temperature_in_celsius, return_temperature)?;
        let mut fuel_power_in_watt = commanded_power_in_watt;
        if supply_temperature_in_celsius < unthrottled_supply_in_celsius {
            fuel_power_in_watt =
                py_div(stream.2, request.burner.efficiency_at(commanded_power_in_watt, return_temperature)?)?;
        }
        Ok(BoilerFiring { fuel_power_in_watt, stream })
    }

    /// `GenericBoiler.fired_circuit`: book the heat a pumped flow carries, and cycle the fuel when throttled.
    ///
    /// # Errors
    /// A `NegativeMassFlowError` refusal for a negative flow, or a `ZeroDivisionError` refusal for a zero efficiency.
    pub fn fired_circuit(request: &FiredCircuitRequest<'_>) -> Result<BoilerFiring, Refusal> {
        let commanded_power_in_watt = request.burner.commanded_power_in_watt(request.control_signal);
        let efficiency =
            request.burner.efficiency_at(commanded_power_in_watt, request.return_temperature_in_celsius)?;
        let stream = fluid_stream_carrying(
            request.pumped.mass_flow_in_kg_per_second,
            request.supply_temperature_in_celsius,
            request.return_temperature_in_celsius,
        )?;
        let is_throttled = request.supply_temperature_in_celsius < request.pumped.supply_temperature_in_celsius;
        let fuel_power_in_watt = if is_throttled { py_div(stream.2, efficiency)? } else { commanded_power_in_watt };
        Ok(BoilerFiring { fuel_power_in_watt, stream })
    }

    /// `GenericBoiler.space_heating_remainder_firing`: the space-heating charge in the rest of a hot-water step.
    ///
    /// The requested ratio is read first, then the remainder's lift and control signal, exactly as Python reads them.
    ///
    /// # Errors
    /// A refusal from a wired ratio outside [0, 1] or from the circuit's commanded firing.
    pub fn space_heating_remainder_firing(&self, inputs: &[f64]) -> Result<Option<(BoilerFiring, f64)>, Refusal> {
        let requested_ratio = self.space_heating_part_load_command.requested_ratio(inputs, &self.component_name)?;
        let lift_in_kelvin = self.inputs.temperature_delta_for_space_heating_remainder.value(inputs);
        let control_signal = self.inputs.control_signal_for_space_heating_remainder.value(inputs);
        if requested_ratio <= 0.0 || lift_in_kelvin <= 0.0 || control_signal <= 0.0 {
            return Ok(None);
        }
        let firing = self.commanded_firing(inputs, FiredCircuit::SpaceHeating, control_signal, lift_in_kelvin)?;
        Ok(Some(firing))
    }

    /// `GenericBoiler.publish_firings`: publish both circuits and the fuel power and combustion loss over both.
    ///
    /// # Errors
    /// A refusal from a firing's energy division or from a negative stream flow.
    pub fn publish_firings(
        &self,
        inputs: &[f64],
        outputs: &mut Outputs,
        space_heating: Option<BoilerFiring>,
        hot_water: Option<BoilerFiring>,
    ) -> Result<(), Refusal> {
        let mut space_heating = space_heating;
        if space_heating.is_none() && !self.construction.pumps_space_heating_loop {
            space_heating = Some(BoilerFiring {
                fuel_power_in_watt: 0.0,
                stream: (
                    self.inputs.water_input_mass_flow_sh.value(inputs),
                    self.inputs.water_input_temperature_sh.value(inputs),
                    0.0,
                ),
            });
        }
        let mut fuel_power_in_watt = 0.0;
        let mut combustion_loss_in_watt = 0.0;
        for (circuit, firing) in [(self.space_heating_circuit, space_heating), (self.hot_water_circuit, hot_water)] {
            match firing {
                None => Self::publish_idle_circuit(inputs, outputs, circuit),
                Some(firing) => {
                    self.publish_firing(outputs, circuit, firing)?;
                    fuel_power_in_watt += firing.fuel_power_in_watt;
                    combustion_loss_in_watt += firing.fuel_power_in_watt - firing.stream.2;
                }
            }
        }
        outputs.set(self.outputs.total_fuel_consumption, fuel_power_in_watt);
        outputs.set(self.outputs.combustion_heat_loss, combustion_loss_in_watt);
        Ok(())
    }

    /// `GenericBoiler.publish_firing`: a firing circuit's flow, supply, heat, fuel and both step energies.
    ///
    /// # Errors
    /// A `ZeroDivisionError` refusal for a zero joules-per-watt-hour divisor.
    pub fn publish_firing(
        &self,
        outputs: &mut Outputs,
        circuit: BoilerCircuitChannels,
        firing: BoilerFiring,
    ) -> Result<(), Refusal> {
        let seconds_per_timestep = self.construction.seconds_per_timestep as f64;
        let joules_per_watt_hour = JOULES_PER_WATT_HOUR;
        outputs.set(self.outputs.total_fuel_consumption, firing.fuel_power_in_watt);
        outputs.set(self.outputs.combustion_heat_loss, firing.fuel_power_in_watt - firing.stream.2);
        outputs.set(circuit.thermal_power, firing.stream.2);
        outputs.set(circuit.thermal_energy, py_div(firing.stream.2 * seconds_per_timestep, joules_per_watt_hour)?);
        outputs
            .set(circuit.fuel_energy, py_div(firing.fuel_power_in_watt * seconds_per_timestep, joules_per_watt_hour)?);
        outputs.set(circuit.supply_temperature, firing.stream.1);
        outputs.set(circuit.mass_flow, firing.stream.0);
        Ok(())
    }

    /// `GenericBoiler.publish_idle_circuit`: no flow, no heat, no fuel, and a supply equal to the return.
    pub fn publish_idle_circuit(inputs: &[f64], outputs: &mut Outputs, circuit: BoilerCircuitChannels) {
        for channel in [circuit.thermal_power, circuit.thermal_energy, circuit.fuel_energy, circuit.mass_flow] {
            outputs.set(channel, 0.0);
        }
        outputs.set(circuit.supply_temperature, circuit.return_temperature.value(inputs));
    }

    /// `GenericBoiler.part_loaded_firing_on_distribution_flow`: keep the read flow, scale heat and fuel by the ratio.
    pub fn part_loaded_firing_on_distribution_flow(
        full_load: BoilerFiring,
        part_load_ratio: f64,
        return_temperature_in_celsius: f64,
    ) -> BoilerFiring {
        if part_load_ratio >= 1.0 {
            return full_load;
        }
        BoilerFiring {
            fuel_power_in_watt: part_load_ratio * full_load.fuel_power_in_watt,
            stream: (
                full_load.stream.0,
                return_temperature_in_celsius + part_load_ratio * (full_load.stream.1 - return_temperature_in_celsius),
                part_load_ratio * full_load.stream.2,
            ),
        }
    }

    /// The circuit Python's `fired` names, as a pair of channels.
    pub fn circuit(&self, fired: FiredCircuit) -> BoilerCircuitChannels {
        match fired {
            FiredCircuit::SpaceHeating => self.space_heating_circuit,
            FiredCircuit::HotWater => self.hot_water_circuit,
        }
    }

    /// The return temperature input of the circuit Python's `fired` names, in °C.
    pub fn return_temperature(&self, inputs: &[f64], fired: FiredCircuit) -> f64 {
        self.circuit(fired).return_temperature.value(inputs)
    }

    /// The part-load command of the circuit Python's `fired` names.
    pub fn part_load_command(&self, fired: FiredCircuit) -> PartLoadCommand {
        match fired {
            FiredCircuit::SpaceHeating => self.space_heating_part_load_command,
            FiredCircuit::HotWater => self.dhw_part_load_command,
        }
    }
}

/// Python's `not 0 <= control_signal <= 1`: a NaN fails every comparison and so is refused.
#[allow(clippy::manual_range_contains)] // Python's chained signal range; a range's `contains` hides the NaN case.
fn signal_in_range(control_signal: f64) -> bool {
    0.0 <= control_signal && control_signal <= 1.0
}

/// `i_simulate`'s operating-mode choice: off, space heating or hot water; every other value is refused.
///
/// # Errors
/// A `ValueError` refusal for an unknown mode, including NaN and the parallel mode 3.
fn fired_of_mode(operating_mode: f64) -> Result<Option<FiredCircuit>, Refusal> {
    if operating_mode == SPACE_HEATING_OPERATING_MODE {
        Ok(Some(FiredCircuit::SpaceHeating))
    } else if operating_mode == HOT_WATER_OPERATING_MODE {
        Ok(Some(FiredCircuit::HotWater))
    } else if operating_mode == OFF_OPERATING_MODE {
        Ok(None)
    } else {
        Err(Refusal::value_error(format!("Unknown operating mode {}", py_float_repr(operating_mode))))
    }
}

/// Python's `{value:.4f}` for the seasonal-efficiency ceiling, with Python's spelling of non-finite values.
pub(crate) fn python_fixed4(value: f64) -> String {
    if value.is_nan() {
        return "nan".to_string();
    }
    if value.is_infinite() {
        return py_float_repr(value);
    }
    format!("{value:.4}")
}

/// Python's `{value:g}` for a boiler's maximal power in a refusal: six significant digits, fixed or scientific.
pub(crate) fn python_g(value: f64) -> String {
    if value.is_nan() || value.is_infinite() {
        return py_float_repr(value);
    }
    if value == 0.0 {
        return if value.is_sign_negative() { "-0" } else { "0" }.to_string();
    }
    let scientific = format!("{value:.5e}");
    let Some((mantissa, exponent_text)) = scientific.split_once('e') else {
        return py_float_repr(value);
    };
    let exponent_value = match exponent_text.parse::<i32>() {
        Ok(exponent) => exponent,
        Err(_) => return py_float_repr(value),
    };
    if !(-4..6).contains(&exponent_value) {
        let trimmed_mantissa = mantissa.trim_end_matches('0').trim_end_matches('.');
        let sign = if exponent_value < 0 { '-' } else { '+' };
        return format!("{}e{}{:02}", trimmed_mantissa, sign, exponent_value.abs());
    }
    let decimals = (5 - exponent_value).max(0) as usize;
    let fixed = format!("{:.*}", decimals, value);
    if fixed.contains('.') {
        fixed.trim_end_matches('0').trim_end_matches('.').to_string()
    } else {
        fixed
    }
}
