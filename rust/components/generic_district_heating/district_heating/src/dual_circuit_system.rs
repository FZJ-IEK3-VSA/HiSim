//! `hisim/components/dual_circuit_system.py`: the heating modes and hot-water rules the substation's step calls.
//!
//! This component uses three things of the module: `HeatingMode(value)`, `DiverterValve.CHARGING_MODES` and
//! `DualCircuitHotWater.return_temperature_in_celsius`. The controller's valve logic, the charge timer and the lift a
//! charge asks for belong to the controller and are not ported here.

use hisim_component::numbers::py_float_repr;
use hisim_component::{InputPort, Refusal};

/// `HeatingMode`: the four positions of a dual-circuit generator's diverter valve.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HeatingMode {
    /// `OFF = 0`: neither circuit runs.
    Off,
    /// `SPACE_HEATING = 1`: only the space-heating circuit runs.
    SpaceHeating,
    /// `DOMESTIC_HOT_WATER = 2`: only the hot-water circuit runs.
    DomesticHotWater,
    /// `SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL = 3`: both circuits run, hot water first.
    SpaceHeatingAndDomesticHotWaterInParallel,
}

impl HeatingMode {
    /// `HeatingMode(value)`: return the member whose value equals the controller's float signal.
    ///
    /// Python's enum looks the value up by equality, so `0.0`, `-0.0` and `1.0` name a member while a fraction, a
    /// NaN or an infinity raise `ValueError` with Python's `repr` of the value.
    ///
    /// # Errors
    /// A `ValueError` refusal with Python's message if the value names no member.
    pub fn from_value(value: f64) -> Result<Self, Refusal> {
        if value == 0.0 {
            return Ok(Self::Off);
        }
        if value == 1.0 {
            return Ok(Self::SpaceHeating);
        }
        if value == 2.0 {
            return Ok(Self::DomesticHotWater);
        }
        if value == 3.0 {
            return Ok(Self::SpaceHeatingAndDomesticHotWaterInParallel);
        }
        Err(Refusal::value_error(format!("{} is not a valid HeatingMode", py_float_repr(value))))
    }
}

/// `DiverterValve.CHARGING_MODES`: the controller modes in which the hot-water circuit runs.
pub const CHARGING_MODES: [HeatingMode; 2] =
    [HeatingMode::DomesticHotWater, HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel];

/// `DualCircuitHotWater`: the hot-water rules a dual-circuit generator and its controller share.
pub struct DualCircuitHotWater;

impl DualCircuitHotWater {
    /// `RETURN_TEMPERATURE_WITHOUT_TANK_IN_CELSIUS`: the hot-water return of a generator without a tank, in °C.
    /// Its hot-water circuit never runs, so the value only marks the circuit's published supply temperature.
    pub const RETURN_TEMPERATURE_WITHOUT_TANK_IN_CELSIUS: f64 = 0.0;

    /// `DualCircuitHotWater.return_temperature_in_celsius`: the tank's step mean, or 0 °C without a tank input.
    ///
    /// A generator without hot-water preparation declares no return input (`None`); a generator with one reads the
    /// input at the position its name was bound to.
    pub fn return_temperature_in_celsius(inputs: &[f64], return_temperature_channel: Option<InputPort>) -> f64 {
        match return_temperature_channel {
            None => Self::RETURN_TEMPERATURE_WITHOUT_TANK_IN_CELSIUS,
            Some(channel) => channel.value(inputs),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use hisim_component::Handover;

    /// A recorded whole-component hand-over of this component, with hot-water preparation.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// Python's enum accepts every integer value written as a float, and `-0.0`, and refuses the rest with Python's
    /// class and `repr`; a subnormal or a negative infinity names no member either. A twin that accepted a fraction,
    /// a NaN or an infinity, or refused `-0.0`, would take another branch than the controller's valve.
    #[test]
    fn heating_mode_accepts_only_the_four_members() {
        assert_eq!(HeatingMode::from_value(0.0).expect("off"), HeatingMode::Off);
        assert_eq!(HeatingMode::from_value(-0.0).expect("off"), HeatingMode::Off);
        assert_eq!(HeatingMode::from_value(1.0).expect("sh"), HeatingMode::SpaceHeating);
        assert_eq!(HeatingMode::from_value(2.0).expect("dhw"), HeatingMode::DomesticHotWater);
        assert_eq!(
            HeatingMode::from_value(3.0).expect("parallel"),
            HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel
        );
        for (value, spelling) in [
            (0.5, "0.5"),
            (4.0, "4.0"),
            (-1.0, "-1.0"),
            (f64::NAN, "nan"),
            (f64::INFINITY, "inf"),
            (f64::NEG_INFINITY, "-inf"),
        ] {
            let error = HeatingMode::from_value(value).expect_err("not a member");
            assert_eq!(error.class_name, "ValueError", "{value}");
            assert_eq!(error.message, format!("{spelling} is not a valid HeatingMode"), "{value}");
        }
        let subnormal = f64::from_bits(1);
        assert!(subnormal > 0.0 && subnormal < f64::MIN_POSITIVE, "the test needs a subnormal mode");
        let error = HeatingMode::from_value(subnormal).expect_err("a subnormal is no member");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.ends_with("is not a valid HeatingMode"), "{error}");
    }

    /// A generator without a tank gets Python's fixed 0 °C whatever its inputs; one with a tank reads the step mean
    /// at the position its port was bound to. A twin that read another position, or defaulted the tank's value,
    /// would charge the hot-water circuit from the wrong return temperature.
    #[test]
    fn the_hot_water_return_is_the_tank_input_or_zero() {
        assert_eq!(DualCircuitHotWater::return_temperature_in_celsius(&[], None), 0.0); // source: hisim/components/dual_circuit_system.py, DualCircuitHotWater.RETURN_TEMPERATURE_WITHOUT_TANK_IN_CELSIUS
        assert_eq!(DualCircuitHotWater::return_temperature_in_celsius(&[50.0, 60.0], None), 0.0);
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let channel = InputPort::bind(&handover, "WaterInputTemperatureDhw").expect("declared");
        let index = handover.input_names.iter().position(|name| name == "WaterInputTemperatureDhw").expect("declared");
        let mut inputs: Vec<f64> = (0..handover.input_names.len()).map(|position| 10.0 + position as f64).collect();
        inputs[index] = 50.0;
        assert_eq!(DualCircuitHotWater::return_temperature_in_celsius(&inputs, Some(channel)), 50.0);
        inputs[index] = 55.0;
        assert_eq!(DualCircuitHotWater::return_temperature_in_celsius(&inputs, Some(channel)), 55.0);
    }

    /// The charging modes are exactly hot water alone and hot water beside space heating: a valve that also charged
    /// in off or space-heating mode would draw heat from the network when the controller asked for none.
    #[test]
    fn the_charging_modes_are_the_two_modes_with_hot_water() {
        assert_eq!(CHARGING_MODES.len(), 2);
        assert_ne!(CHARGING_MODES[0], CHARGING_MODES[1]);
        assert!(CHARGING_MODES.contains(&HeatingMode::DomesticHotWater));
        assert!(CHARGING_MODES.contains(&HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel));
        assert!(!CHARGING_MODES.contains(&HeatingMode::Off));
        assert!(!CHARGING_MODES.contains(&HeatingMode::SpaceHeating));
    }
}
