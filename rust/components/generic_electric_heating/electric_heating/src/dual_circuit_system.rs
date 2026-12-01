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
    //! Unit tests of the heater's hot-water rules: which mode a value names, which modes charge the tank, and where
    //! the hot-water return comes from. `tests/rust_twins/test_electric_heating.py` compares the crate with Python
    //! live; these tests name the laws, the branch an edge takes and the refusals a caller reads.

    use super::*;
    use crate::ports::ElectricHeatingHotWaterInputs;
    use hisim_component::numbers::py_float_repr;
    use hisim_component::Handover;

    /// Python's enum `ValueError` names the value it refuses as Python's `repr` spells it.
    const NOT_A_MODE: &str = "is not a valid HeatingMode"; // source: Python's enum.Enum __new__, values spelled by hisim_component::numbers::py_float_repr

    /// A recorded whole hand-over whose hot-water return input is wired.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// The four integer values and `-0.0` name the four members; a mode the enum does not name would otherwise
    /// silently pick a heating branch and heat water the controller never asked for.
    #[test]
    fn only_the_four_named_modes_and_minus_zero_are_accepted() {
        for (value, mode) in [
            (0.0, HeatingMode::Off),
            (-0.0, HeatingMode::Off),
            (1.0, HeatingMode::SpaceHeating),
            (2.0, HeatingMode::DomesticHotWater),
            (3.0, HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel),
        ] {
            assert_eq!(HeatingMode::from_value(value).expect("a member"), mode, "mode {value}");
        }
    }

    /// An unnamed mode is refused with Python's class and the value in Python's spelling: a swallowed invalid mode
    /// would let a broken controller run a charge, and a renamed class would reach a caller as the wrong exception.
    #[test]
    fn an_unnamed_mode_is_refused_with_pythons_class_and_message() {
        for value in [4.0, 2.5, -1.0, f64::NAN, f64::INFINITY, f64::NEG_INFINITY, 1e300, f64::from_bits(1)] {
            let refusal = HeatingMode::from_value(value).expect_err("not a member");
            assert_eq!(refusal.class_name, "ValueError", "{value}");
            assert_eq!(refusal.message, format!("{} {NOT_A_MODE}", py_float_repr(value)), "{value}");
        }
    }

    /// Only the two hot-water modes charge the tank; adding space heating to `CHARGING_MODES` would start a charge
    /// while the controller asks for the rooms only.
    #[test]
    fn charging_modes_are_exactly_the_two_hot_water_modes() {
        assert_eq!(
            DiverterValve::CHARGING_MODES,
            [HeatingMode::DomesticHotWater, HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel]
        );
        assert!(DiverterValve::CHARGING_MODES.contains(&HeatingMode::DomesticHotWater));
        assert!(DiverterValve::CHARGING_MODES.contains(&HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel));
        assert!(!DiverterValve::CHARGING_MODES.contains(&HeatingMode::SpaceHeating));
        assert!(!DiverterValve::CHARGING_MODES.contains(&HeatingMode::Off));
    }

    /// A heater without a tank idles its hot-water circuit at Python's 0 °C; one with a tank reads that tank's step
    /// mean. A return read from another port, or a tank temperature used without a tank, would heat an absent circuit.
    #[test]
    fn the_return_temperature_comes_from_the_tank_or_zero() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let hot_water = ElectricHeatingHotWaterInputs::bind(&handover).expect("binds");
        let values = vec![50.0; handover.input_names.len()];
        assert_eq!(
            DualCircuitHotWater::return_temperature_in_celsius(&values, Some(hot_water.water_input_temperature_dhw)),
            50.0
        );
        assert_eq!(
            DualCircuitHotWater::return_temperature_in_celsius(&values, None),
            DualCircuitHotWater::RETURN_TEMPERATURE_WITHOUT_TANK_IN_CELSIUS
        );
        let without_a_tank_in_celsius = 0.0; // source: hisim/components/dual_circuit_system.py, DualCircuitHotWater.RETURN_TEMPERATURE_WITHOUT_TANK_IN_CELSIUS
        assert_eq!(DualCircuitHotWater::RETURN_TEMPERATURE_WITHOUT_TANK_IN_CELSIUS, without_a_tank_in_celsius);
    }
}
