//! `hisim/energy_port.py`: the Wh one step of a fuel's mass flow carries by its lower heating value.
//!
//! `GasMeter.__init__` computes `1e3 * EnergyPort.kilowatt_hours_per_step(KG_PER_SEC, seconds_per_timestep,
//! EnergyPort.carrier_of_fuel(gas_loadtype))`. The mass-flow branch of `kilowatt_hours_per_step` is
//! `1.0 * seconds * lower_heating_value_in_joule_per_kg / 3.6e6`, and the lower heating value per kg is
//! `PhysicsConfig`'s per-m³ value divided by the fuel's density. Every operation keeps Python's order, since the
//! factor multiplies a whole channel's sum and the bits of that product matter.

use hisim_component::Refusal;

use crate::configuration::PhysicsConfig;
use crate::loadtypes::{EnergyBalanceCarrier, LoadTypes, Units};

/// `EnergyPort.JOULES_PER_KILOWATT_HOUR`: J in one kWh.
pub const JOULES_PER_KILOWATT_HOUR: f64 = 3.6e6;
/// `EnergyPort.MASS_FLOW_UNITS_IN_KG_PER_SECOND[lt.Units.KG_PER_SEC]`: kg/s of one kg/s.
pub const MASS_FLOW_UNITS_IN_KG_PER_SECOND: f64 = 1.0;
/// `EnergyPort.POWER_UNITS_IN_KILOWATT[lt.Units.WATT]`: kW of one W.
pub const POWER_UNITS_IN_KILOWATT_OF_WATT: f64 = 1e-3;
/// `EnergyPort.POWER_UNITS_IN_KILOWATT[lt.Units.KILOWATT]`: kW of one kW.
pub const POWER_UNITS_IN_KILOWATT_OF_KILOWATT: f64 = 1.0;
/// `3600.0` of `EnergyPort.kilowatt_hours_per_step`: the seconds in one hour.
pub const SECONDS_PER_HOUR: f64 = 3600.0;
/// `1e3` of `GasMeter.__init__`: W in one kW.
pub const WATT_PER_KILOWATT: f64 = 1e3;
/// `EnergyPort.MASS_FLOW_FUELS`' carriers, in the Python declaration's order, for a unit refusal.
const MASS_FLOW_FUELS_IN_MESSAGE: &str = "hydrogen, natural_gas, heating_oil, pellets, wood_chips";

/// `EnergyPort.FUEL_CARRIERS`: the balance carrier of a fuel a component names by its `lt.LoadTypes`.
///
/// # Errors
/// A `ValueError` refusal, with Python's message, for a load type the mapping does not hold.
pub fn carrier_of_fuel(load_type: LoadTypes) -> Result<EnergyBalanceCarrier, Refusal> {
    Ok(match load_type {
        LoadTypes::Gas => EnergyBalanceCarrier::NaturalGas,
        LoadTypes::Oil => EnergyBalanceCarrier::HeatingOil,
        LoadTypes::Pellets => EnergyBalanceCarrier::Pellets,
        LoadTypes::WoodChips => EnergyBalanceCarrier::WoodChips,
        LoadTypes::GreenHydrogen => EnergyBalanceCarrier::Hydrogen,
        LoadTypes::Diesel => EnergyBalanceCarrier::Diesel,
        LoadTypes::DistrictHeating => EnergyBalanceCarrier::DistrictHeat,
        LoadTypes::Electricity => EnergyBalanceCarrier::Electricity,
        other => {
            return Err(Refusal::value_error(format!(
                "{} is not a fuel with an energy-balance carrier.",
                other.python_repr()
            )))
        }
    })
}

/// `EnergyPort.MASS_FLOW_FUELS`: the load type under which `PhysicsConfig` states a fuel's heating value.
fn fuel_of_carrier(carrier: EnergyBalanceCarrier) -> Option<LoadTypes> {
    match carrier {
        EnergyBalanceCarrier::Hydrogen => Some(LoadTypes::GreenHydrogen),
        EnergyBalanceCarrier::NaturalGas => Some(LoadTypes::Gas),
        EnergyBalanceCarrier::HeatingOil => Some(LoadTypes::Oil),
        EnergyBalanceCarrier::Pellets => Some(LoadTypes::Pellets),
        EnergyBalanceCarrier::WoodChips => Some(LoadTypes::WoodChips),
        EnergyBalanceCarrier::Diesel | EnergyBalanceCarrier::DistrictHeat | EnergyBalanceCarrier::Electricity => None,
    }
}

/// `EnergyPort.lower_heating_value_in_joule_per_kg`: the fuel's stated net calorific value, in J/kg.
///
/// # Errors
/// A `ValueError` refusal, with Python's message, for a carrier with no stated heating value.
pub fn lower_heating_value_in_joule_per_kg(carrier: EnergyBalanceCarrier) -> Result<f64, Refusal> {
    let fuel = fuel_of_carrier(carrier).ok_or_else(|| {
        Refusal::value_error(format!(
            "{} has no stated lower heating value: it is no fuel a port counts as a mass flow.",
            carrier.python_value()
        ))
    })?;
    Ok(PhysicsConfig::get_properties_for_energy_carrier(fuel)?.lower_heating_value_in_joule_per_kg)
}

/// `EnergyPort.validate_unit`'s refusal for a unit a port of `carrier` cannot be read in.
fn unit_refusal(unit: Units, carrier: EnergyBalanceCarrier) -> Refusal {
    Refusal::value_error(format!(
        "An energy port must be a power or an energy, or the mass flow (kg/s) of a fuel with a stated lower heating \
         value ({MASS_FLOW_FUELS_IN_MESSAGE}); not {} for {}.",
        unit.python_repr(),
        carrier.python_value()
    ))
}

/// `EnergyPort.validate_unit`: a power, an energy, or a fuel's mass flow in kg/s.
///
/// # Errors
/// A `ValueError` refusal, with Python's message, for every other unit or a carrier that is no mass-flow fuel.
pub fn validate_unit(unit: Units, carrier: EnergyBalanceCarrier) -> Result<(), Refusal> {
    if unit.is_energy_in_kilowatt_hour() || unit.is_power_in_kilowatt() {
        return Ok(());
    }
    if unit == Units::KgPerSec && fuel_of_carrier(carrier).is_some() {
        return Ok(());
    }
    Err(unit_refusal(unit, carrier))
}

/// `EnergyPort.kilowatt_hours_per_step`: the factor from one step's value in `unit` to kWh.
///
/// The branch a gas meter's `KG_PER_SEC` call takes is `1.0 * seconds * lower_heating_value / 3.6e6`; the other
/// branches are kept because Python's method holds them and the constructor calls the method, not the branch.
///
/// # Errors
/// A `ValueError` refusal for a unit the port cannot read, or a carrier with no stated heating value.
pub fn kilowatt_hours_per_step(
    unit: Units,
    seconds_per_timestep: f64,
    carrier: EnergyBalanceCarrier,
) -> Result<f64, Refusal> {
    validate_unit(unit, carrier)?;
    let factor = match unit {
        Units::WattHour => 1e-3,
        Units::Kwh | Units::KwhPerTimestep => 1.0,
        Units::Joule => 1.0 / JOULES_PER_KILOWATT_HOUR,
        Units::Kilojoule => 1.0 / 3.6e3,
        Units::Watt => POWER_UNITS_IN_KILOWATT_OF_WATT * seconds_per_timestep / SECONDS_PER_HOUR,
        Units::Kilowatt => POWER_UNITS_IN_KILOWATT_OF_KILOWATT * seconds_per_timestep / SECONDS_PER_HOUR,
        Units::KgPerSec => {
            MASS_FLOW_UNITS_IN_KG_PER_SECOND * seconds_per_timestep * lower_heating_value_in_joule_per_kg(carrier)?
                / JOULES_PER_KILOWATT_HOUR
        }
        other => return Err(unit_refusal(other, carrier)),
    };
    Ok(factor)
}

/// `GasMeter.__init__`'s `self.watt_hours_per_step_of_one_kilogram_per_second`, in Wh.
///
/// `1e3 * EnergyPort.kilowatt_hours_per_step(lt.Units.KG_PER_SEC, seconds_per_timestep,
/// EnergyPort.carrier_of_fuel(gas_loadtype))`, with the three calls in Python's order.
///
/// # Errors
/// A `ValueError` refusal if the gas is no fuel with a balance carrier or has no stated heating value.
pub fn watt_hours_per_step_of_one_kilogram_per_second(
    seconds_per_timestep: f64,
    gas_loadtype: LoadTypes,
) -> Result<f64, Refusal> {
    let carrier = carrier_of_fuel(gas_loadtype)?;
    let kilowatt_hours = kilowatt_hours_per_step(Units::KgPerSec, seconds_per_timestep, carrier)?;
    Ok(WATT_PER_KILOWATT * kilowatt_hours)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Python's `GasMeter.__init__` derives six factors, recorded with `python -c` from `PhysicsConfig` and
    /// `EnergyPort.kilowatt_hours_per_step`: two gases at 900 s, 60 s and 3600 s.
    #[test]
    fn the_two_gases_factors_are_pythons_at_three_step_lengths() {
        let expected = [
            (LoadTypes::Gas, 900.0, 12506968.641114982),
            (LoadTypes::GreenHydrogen, 900.0, 29989431.527422406),
            (LoadTypes::Gas, 60.0, 833797.9094076655),
            (LoadTypes::GreenHydrogen, 60.0, 1999295.4351614935),
            (LoadTypes::Gas, 3600.0, 50027874.56445993),
            (LoadTypes::GreenHydrogen, 3600.0, 119957726.10968962),
        ];
        for (gas, seconds, want) in expected {
            let have = watt_hours_per_step_of_one_kilogram_per_second(seconds, gas).expect("a fuel");
            assert_eq!(have, want, "{gas:?} at {seconds} s");
        }
    }

    /// The carrier mapping, the heating-value refusal and `validate_unit` keep Python's classes and messages.
    #[test]
    fn carriers_and_units_refuse_as_python_does() {
        assert_eq!(carrier_of_fuel(LoadTypes::Gas).expect("gas"), EnergyBalanceCarrier::NaturalGas);
        assert_eq!(carrier_of_fuel(LoadTypes::GreenHydrogen).expect("hydrogen"), EnergyBalanceCarrier::Hydrogen);
        let not_a_fuel = carrier_of_fuel(LoadTypes::Any).expect_err("Any is no fuel");
        assert_eq!(
            not_a_fuel.python_message(),
            "ValueError: <LoadTypes.ANY: 'Any'> is not a fuel with an energy-balance carrier."
        );
        let no_heating_value = lower_heating_value_in_joule_per_kg(EnergyBalanceCarrier::Electricity)
            .expect_err("electricity has no heating value");
        assert_eq!(
            no_heating_value.message,
            "electricity has no stated lower heating value: it is no fuel a port counts as a mass flow."
        );
        let unit = validate_unit(Units::Celsius, EnergyBalanceCarrier::Hydrogen).expect_err("°C is no energy");
        assert_eq!(unit.class_name, "ValueError");
        assert!(unit.message.contains("not <Units.CELSIUS: '°C'> for hydrogen."), "{unit}");
        assert!(validate_unit(Units::KgPerSec, EnergyBalanceCarrier::NaturalGas).is_ok());
        assert!(validate_unit(Units::WattHour, EnergyBalanceCarrier::Hydrogen).is_ok());
    }
}
