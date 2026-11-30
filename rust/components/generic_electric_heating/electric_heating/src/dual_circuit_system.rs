//! The hot-water rules of HiSim's `hisim/components/dual_circuit_system.py` that `ElectricHeating` calls.
//!
//! The heater reads the controller's mode as `HeatingMode(value)`, asks `DiverterValve.CHARGING_MODES` whether a
//! charge runs, and reads the tank's step mean through `DualCircuitHotWater.return_temperature_in_celsius`. The
//! controller's charge rules, hysteresis checks and priority timer belong to other components and are not mirrored
//! here.

use hisim_component::numbers::py_float_repr;
use hisim_component::{InputPort, Refusal};

use crate::ports::read;

/// `HeatingMode`: where a dual-circuit generator sends its heat.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HeatingMode {
    /// `OFF = 0`: no heat.
    Off,
    /// `SPACE_HEATING = 1`: the rooms only.
    SpaceHeating,
    /// `DOMESTIC_HOT_WATER = 2`: the hot-water tank only.
    DomesticHotWater,
    /// `SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL = 3`: both circuits at once.
    SpaceHeatingAndDomesticHotWaterInParallel,
}

impl HeatingMode {
    /// `HeatingMode(value)`: the member whose integer value equals the controller's float input.
    ///
    /// Python's enum compares by equality, so `-0.0` is `OFF`; a NaN, an infinity, a fraction and every other
    /// value are refused with Python's enum `ValueError` and its `repr` of the value.
    ///
    /// # Errors
    /// A `ValueError` refusal named as Python's enum messages are.
    pub fn from_value(value: f64) -> Result<Self, Refusal> {
        if value == 0.0 {
            Ok(Self::Off)
        } else if value == 1.0 {
            Ok(Self::SpaceHeating)
        } else if value == 2.0 {
            Ok(Self::DomesticHotWater)
        } else if value == 3.0 {
            Ok(Self::SpaceHeatingAndDomesticHotWaterInParallel)
        } else {
            Err(Refusal::value_error(format!("{} is not a valid HeatingMode", py_float_repr(value))))
        }
    }
}

/// `DiverterValve`: the modes in which a hot-water charge runs.
pub struct DiverterValve;

impl DiverterValve {
    /// `DiverterValve.CHARGING_MODES`: hot water alone, or in parallel with space heating.
    pub const CHARGING_MODES: [HeatingMode; 2] =
        [HeatingMode::DomesticHotWater, HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel];
}

/// `DualCircuitHotWater`: the hot-water rules a dual-circuit generator and its controller share.
pub struct DualCircuitHotWater;

impl DualCircuitHotWater {
    /// `RETURN_TEMPERATURE_WITHOUT_TANK_IN_CELSIUS`: the return of a generator with no hot-water tank, in °C.
    pub const RETURN_TEMPERATURE_WITHOUT_TANK_IN_CELSIUS: f64 = 0.0;

    /// `return_temperature_in_celsius`: the tank's step mean, or 0 °C when the heater declares no return input.
    ///
    /// Python's `stsv.get_input_value` is a read of the wired input; [`read`] also gives 0.0 for an unwired one.
    pub fn return_temperature_in_celsius(inputs: &[f64], return_temperature_channel: Option<InputPort>) -> f64 {
        match return_temperature_channel {
            None => Self::RETURN_TEMPERATURE_WITHOUT_TANK_IN_CELSIUS,
            Some(channel) => read(channel, inputs),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ports::ElectricHeatingHotWaterInputs;
    use hisim_component::Handover;

    /// A recorded whole hand-over whose hot-water return input is wired.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// A mode the enum does not name would otherwise silently pick a heating branch.
    #[test]
    fn heating_modes_and_their_refusals_match_python() {
        assert_eq!(HeatingMode::from_value(-0.0).expect("minus zero is off"), HeatingMode::Off);
        assert_eq!(HeatingMode::from_value(1.0).expect("one"), HeatingMode::SpaceHeating);
        assert_eq!(HeatingMode::from_value(2.0).expect("two"), HeatingMode::DomesticHotWater);
        assert_eq!(
            HeatingMode::from_value(3.0).expect("three"),
            HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel
        );
        for (value, message) in [
            (4.0, "4.0 is not a valid HeatingMode"),
            (2.5, "2.5 is not a valid HeatingMode"),
            (-1.0, "-1.0 is not a valid HeatingMode"),
            (f64::NAN, "nan is not a valid HeatingMode"),
            (f64::INFINITY, "inf is not a valid HeatingMode"),
            (f64::NEG_INFINITY, "-inf is not a valid HeatingMode"),
            (1e300, "1e+300 is not a valid HeatingMode"),
        ] {
            let refusal = HeatingMode::from_value(value).expect_err("not a member");
            assert_eq!(refusal.class_name, "ValueError", "{value}");
            assert_eq!(refusal.message, message, "{value}");
        }
        assert!(DiverterValve::CHARGING_MODES.contains(&HeatingMode::DomesticHotWater));
        assert!(DiverterValve::CHARGING_MODES.contains(&HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel));
        assert!(!DiverterValve::CHARGING_MODES.contains(&HeatingMode::SpaceHeating));
        assert!(!DiverterValve::CHARGING_MODES.contains(&HeatingMode::Off));
    }

    /// A heater without a tank idles its hot-water circuit at 0 °C; one with a tank reads its step mean.
    #[test]
    fn the_return_temperature_comes_from_the_tank_or_zero() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let hot_water = ElectricHeatingHotWaterInputs::bind(&handover).expect("binds");
        let values = vec![52.3; handover.input_names.len()];
        assert_eq!(
            DualCircuitHotWater::return_temperature_in_celsius(&values, Some(hot_water.water_input_temperature_dhw)),
            52.3
        );
        assert_eq!(DualCircuitHotWater::return_temperature_in_celsius(&values, None), 0.0);
    }
}
