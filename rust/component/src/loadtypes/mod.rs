//! `hisim/loadtypes.py`: the enums a component declares its ports, energy ports and tags with, one mirror for every
//! crate (bead 4fhq.78).
//!
//! [`members`] is generated from the Python enums by `python -m tests.rust_references.loadtypes_mirror` and kept
//! current by `tests/test_rust_loadtypes_mirror.py`: every enum, every member's name, value and the spellings a
//! realized configuration may write it in, each through [`crate::python_enum!`], so `LoadTypes::Electricity.name()`
//! is `"ELECTRICITY"`, `Units::Watt.value()` is `"W"` and `ComponentType::Battery.qualified_name()` is
//! `"ComponentType.BATTERY"`. A crate names a member through these enums and never spells it itself.
//!
//! The enums' methods are ported here by hand, each with Python's rule: [`InstallationLocation::releases_into_heated_zone`],
//! [`DistrictNames::is_district`], [`CalorificBasis::reported_for`], [`OutputAggregation::units_averaged_by_default`]
//! and [`OutputAggregation::of_unit`].

mod members;

pub use members::*;

use crate::{Refusal, WireEnum};

impl InstallationLocation {
    /// `InstallationLocation.releases_into_heated_zone`: whether a device standing here releases its heat into the
    /// building's heated zone; true for the heated zone only, since an unheated space or outdoors loses the heat out
    /// of the house.
    #[must_use]
    pub const fn releases_into_heated_zone(self) -> bool {
        matches!(self, Self::HeatedZone)
    }
}

impl DistrictNames {
    /// `DistrictNames.is_district`: whether a component's building is a district, by comparing it with the members'
    /// values; a missing building is never one.
    #[must_use]
    pub fn is_district(building: Option<&str>) -> bool {
        building.is_some_and(|building| Self::MEMBERS.iter().any(|member| member.value() == building))
    }
}

impl CalorificBasis {
    /// `CalorificBasis.reported_for`'s fuels and their bases, in Python's dictionary order: gas and hydrogen on the
    /// gross calorific value, the oil and the solid and liquid fuels on the net one.
    const REPORTED_BASES: [(LoadTypes, Self); 6] = [
        (LoadTypes::Gas, Self::Gross),
        (LoadTypes::GreenHydrogen, Self::Gross),
        (LoadTypes::Oil, Self::Net),
        (LoadTypes::Pellets, Self::Net),
        (LoadTypes::WoodChips, Self::Net),
        (LoadTypes::Diesel, Self::Net),
    ];

    /// `CalorificBasis.reported_for`: the basis HiSim reports a fuel's energy on.
    ///
    /// # Errors
    /// Python's `ValueError` for a load type that is no fuel, naming the fuels by their values.
    pub fn reported_for(fuel: LoadTypes) -> Result<Self, Refusal> {
        if let Some((_, basis)) = Self::REPORTED_BASES.iter().find(|(reported, _)| *reported == fuel) {
            return Ok(*basis);
        }
        let fuels: Vec<&str> = Self::REPORTED_BASES.iter().map(|(reported, _)| reported.value()).collect();
        Err(Refusal::new(
            "ValueError",
            format!("{} is no fuel and has no calorific basis; the fuels are {}.", fuel.value(), fuels.join(", ")),
        ))
    }
}

impl OutputAggregation {
    /// `OutputAggregation.units_averaged_by_default`: the rates and states, which keep their unit when averaged.
    pub const UNITS_AVERAGED_BY_DEFAULT: [Units; 12] = [
        Units::Celsius,
        Units::Kelvin,
        Units::Any,
        Units::MeterPerSecond,
        Units::Degrees,
        Units::Watt,
        Units::Kilowatt,
        Units::WattPerSquareMeter,
        Units::KgPerSec,
        Units::Percent,
        Units::Fraction,
        Units::Pascal,
    ];

    /// `OutputAggregation.units_averaged_by_default`, as a slice.
    #[must_use]
    pub const fn units_averaged_by_default() -> &'static [Units] {
        &Self::UNITS_AVERAGED_BY_DEFAULT
    }

    /// `OutputAggregation.of_unit`: `MEAN` for a unit averaged by default, `SUM` for every other.
    #[must_use]
    pub fn of_unit(unit: Units) -> Self {
        if Self::UNITS_AVERAGED_BY_DEFAULT.contains(&unit) {
            Self::Mean
        } else {
            Self::Sum
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A member reads back from its name and from its value, and a word that names no member is refused, so a
    /// realized configuration decodes to one member whichever spelling the file wrote.
    #[test]
    fn every_member_reads_back_from_its_name_and_its_value() {
        fn round_trips<E: WireEnum + PartialEq + std::fmt::Debug>() {
            for &member in E::MEMBERS {
                assert_eq!(E::from_wire(member.python_name()), Some(member), "{}", member.python_name());
                assert_eq!(E::from_wire(member.python_value()), Some(member), "{}", member.python_value());
            }
            assert_eq!(E::from_wire("no such member"), None);
        }
        round_trips::<LoadTypes>();
        round_trips::<Units>();
        round_trips::<ComponentType>();
        round_trips::<InandOutputType>();
        round_trips::<EnergyRole>();
        round_trips::<EnergyBalanceCarrier>();
        round_trips::<EnvironmentNode>();
        round_trips::<InstallationLocation>();
        round_trips::<OutputAggregation>();
    }

    /// The inherent `name`, `value` and `qualified_name` agree with the [`WireEnum`] data, so a declaration and the
    /// configuration reader spell a member alike.
    #[test]
    fn the_const_spellings_are_the_wire_enum_s() {
        for &unit in Units::MEMBERS {
            assert_eq!(unit.name(), unit.python_name());
            assert_eq!(unit.value(), unit.python_value());
            assert_eq!(unit.qualified_name(), format!("{}.{}", Units::PYTHON_NAME, unit.name()));
        }
    }

    /// Only the heated zone keeps a device's heat in the house.
    #[test]
    fn only_the_heated_zone_releases_heat_into_the_building() {
        let releasing: Vec<_> =
            InstallationLocation::MEMBERS.iter().filter(|location| location.releases_into_heated_zone()).collect();
        assert_eq!(releasing, [&InstallationLocation::HeatedZone]);
    }

    /// A district is recognised by a member's value, not its name, and a missing building is none.
    #[test]
    fn a_district_is_named_by_a_member_s_value() {
        for &district in DistrictNames::MEMBERS {
            assert!(DistrictNames::is_district(Some(district.value())));
        }
        let renamed = DistrictNames::MEMBERS.iter().find(|district| district.name() != district.value());
        if let Some(district) = renamed {
            assert!(!DistrictNames::is_district(Some(district.name())));
        }
        assert!(!DistrictNames::is_district(Some("BUI1")));
        assert!(!DistrictNames::is_district(None));
    }

    /// Every fuel has exactly one basis, and electricity, district heat and water have none and are refused by
    /// Python's class with every fuel named.
    #[test]
    fn every_fuel_has_one_basis_and_a_non_fuel_is_refused() {
        let fuels: Vec<LoadTypes> = CalorificBasis::REPORTED_BASES.iter().map(|(fuel, _)| *fuel).collect();
        for &fuel in &fuels {
            assert!(CalorificBasis::reported_for(fuel).is_ok(), "{}", fuel.name());
        }
        assert_eq!(CalorificBasis::reported_for(LoadTypes::Gas).ok(), Some(CalorificBasis::Gross));
        for non_fuel in [LoadTypes::Electricity, LoadTypes::Districtheating, LoadTypes::Water] {
            let refusal = CalorificBasis::reported_for(non_fuel).expect_err("no fuel");
            assert_eq!(refusal.class_name, "ValueError");
            assert!(refusal.message.starts_with(non_fuel.value()), "{}", refusal.message);
            assert!(fuels.iter().all(|fuel| refusal.message.contains(fuel.value())), "{}", refusal.message);
        }
    }

    /// A power, a temperature and a fraction are averaged; an energy and a volume are summed.
    #[test]
    fn rates_and_states_are_averaged_and_amounts_summed() {
        for unit in [Units::Watt, Units::Celsius, Units::Fraction] {
            assert_eq!(OutputAggregation::of_unit(unit), OutputAggregation::Mean, "{}", unit.name());
        }
        for unit in [Units::WattHour, Units::Kwh, Units::Liter] {
            assert_eq!(OutputAggregation::of_unit(unit), OutputAggregation::Sum, "{}", unit.name());
        }
        assert!(OutputAggregation::units_averaged_by_default().contains(&Units::Watt));
    }
}
