//! Unit tests of the laws, branches and refusals of the heating curve that the component harness cannot name: the
//! curve's endpoints and its emitter exponent, the raise applied on heating days only, the cooling floor, which
//! branch an infinity, a NaN, `-0.0` or a subnormal day mean takes, Python's order of operations, an invariant over
//! many day means, the stateless lifecycle, the values the constructor derives from a hand-over, and every refusal
//! with Python's exception class and the part of its message a caller reads.
//!
//! Every expected number below is worked out from the law the function implements, with round inputs: on a heating
//! day `A` is the (raised) room set temperature, `x = (A - T_day) / (A - T_design)` and the supply is
//! `A + x ** (1 / n) * (T_max - A)`; on a warmer day it is `max(T_room, 19 °C)`. No value here was copied from a
//! Python run. `tests/rust_twins/test_heating_curve.py` compares both implementations live on its cases and on the
//! recorded traces, so bit-for-bit agreement with Python is the harness's job, not a unit test's. Fixed external
//! values (the 19 °C cooling floor and Python's emitter table) name their source on the line that states them.
//!
//! The hand-over is the whole component's interface: a realized configuration, the run's simulation parameters and
//! its ports. The tests build it in `/task/handover_example.json`'s shape.

use hisim_component::{Component, Handover, Outputs, Refusal, StateValue, Step, WireEnum};
use serde_json::{json, Map, Value};

use crate::config::{
    HeatDistributionSystemType, COMPONENT_ID_FIELD, DESIGN_DAY_FIELD, EMITTER_FIELD, ROOM_FIELD, THRESHOLD_FIELD,
};
use crate::heating_curve::{
    is_heating_season, supply_temperature_set_in_celsius, EmitterDesign, HeatingSeasonRequest,
    SupplyTemperatureRequest, MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS,
};
use crate::ports::{
    HeatingCurveInputs, HeatingCurveOutputs, BUILDING_TEMPERATURE_MODIFIER, DAILY_AVERAGE_OUTSIDE_TEMPERATURE,
    HEATING_SEASON, SPACE_HEATING_SUPPLY_TEMPERATURE_SET,
};
use crate::HeatingCurveTwin;

/// The example hand-over's inputs, in the order the component receives their values.
const INPUT_NAMES: [&str; 2] = [DAILY_AVERAGE_OUTSIDE_TEMPERATURE, BUILDING_TEMPERATURE_MODIFIER];
/// The example hand-over's outputs, in the order the component answers.
const OUTPUT_NAMES: [&str; 2] = [SPACE_HEATING_SUPPLY_TEMPERATURE_SET, HEATING_SEASON];
/// The 20 °C room of the example hand-over, in °C.
const ROOM_IN_CELSIUS: f64 = 20.0;
/// The -7 °C design day of the example hand-over, in °C.
const DESIGN_DAY_IN_CELSIUS: f64 = -7.0;
/// The 18 °C heating threshold of the example hand-over, in °C.
const THRESHOLD_IN_CELSIUS: f64 = 18.0;
/// The lowest supply temperature Python's class allows in the cooling case, in °C.
const COOLING_FLOOR_IN_CELSIUS: f64 = 19.0; // source: HeatingCurveController.MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS, hisim/components/heating_curve.py (suissetec, "Kühlung mit Fussbodenheizung", 2021)

/// One configuration's four resolved fields and the design point its emitter type states.
struct ExpectedConstruction {
    /// The case's name, in an assertion.
    name: &'static str,
    /// The configuration's emitter type, as strict JSON spells it.
    emitter: &'static str,
    /// The resolved heating threshold, in °C.
    threshold: f64,
    /// The resolved design day, in °C.
    design_day: f64,
    /// The resolved room set temperature, in °C.
    room: f64,
    /// The design point `EmitterDesign.for_type` derives from the emitter type.
    design_point: EmitterDesign,
    /// The run's step length, in s.
    seconds_per_timestep: i64,
}

/// `EmitterDesign.for_type`'s floor-heating design point: 35/28 °C with exponent 1.1.
fn floor_heating() -> EmitterDesign {
    EmitterDesign {
        maximal_supply_temperature_in_celsius: 35.0, // source: EmitterDesign.for_type, hisim/components/heating_curve.py (hplib heating-system table)
        maximal_return_temperature_in_celsius: 28.0, // source: EmitterDesign.for_type, hisim/components/heating_curve.py (hplib heating-system table)
        exponent: 1.1, // source: EmitterDesign.for_type, hisim/components/heating_curve.py (hplib heating-system table)
    }
}

/// `EmitterDesign.for_type`'s low-temperature radiator design point: 55/45 °C with exponent 1.2.
fn low_temperature_radiator() -> EmitterDesign {
    EmitterDesign {
        maximal_supply_temperature_in_celsius: 55.0, // source: EmitterDesign.for_type, hisim/components/heating_curve.py (hplib heating-system table)
        maximal_return_temperature_in_celsius: 45.0, // source: EmitterDesign.for_type, hisim/components/heating_curve.py (hplib heating-system table)
        exponent: 1.2, // source: EmitterDesign.for_type, hisim/components/heating_curve.py (hplib heating-system table)
    }
}

/// `EmitterDesign.for_type`'s radiator design point: 70/55 °C with exponent 1.3.
fn radiator() -> EmitterDesign {
    EmitterDesign {
        maximal_supply_temperature_in_celsius: 70.0, // source: EmitterDesign.for_type, hisim/components/heating_curve.py (hplib heating-system table)
        maximal_return_temperature_in_celsius: 55.0, // source: EmitterDesign.for_type, hisim/components/heating_curve.py (hplib heating-system table)
        exponent: 1.3, // source: EmitterDesign.for_type, hisim/components/heating_curve.py (hplib heating-system table)
    }
}

/// A strict-JSON whole hand-over of a 900 s floor-heating curve, in `/task/handover_example.json`'s shape.
fn handover() -> Value {
    let mut config = Map::new();
    config.insert(
        COMPONENT_ID_FIELD.to_owned(),
        json!({"name": "HeatingCurveController", "building": null, "unit": null}),
    );
    config.insert(THRESHOLD_FIELD.to_owned(), json!(THRESHOLD_IN_CELSIUS));
    config.insert(EMITTER_FIELD.to_owned(), json!(HeatDistributionSystemType::FloorHeating.value()));
    config.insert(DESIGN_DAY_FIELD.to_owned(), json!(DESIGN_DAY_IN_CELSIUS));
    config.insert(ROOM_FIELD.to_owned(), json!(ROOM_IN_CELSIUS));
    json!({
        "twin": "heating_curve",
        "class": "hisim.components.heating_curve.HeatingCurveController",
        "component_name": "HeatingCurveController",
        "config_class": "hisim.components.heating_curve.HeatingCurveControllerConfig",
        "config": Value::Object(config),
        "seconds_per_timestep": 900,
        "input_names": INPUT_NAMES,
        "connected_inputs": [true, true],
        "output_names": OUTPUT_NAMES,
        "simulation_parameters": {
            "start_date": "2021-01-04T00:00:00",
            "end_date": "2021-01-11T00:00:00",
            "seconds_per_timestep": 900,
            "year": 2021,
            "timesteps": 672,
            "country": "DE",
            "weather_year": null,
            "part_load_above_seconds": 600.0,
            "surplus_control": true,
            "multiple_buildings": false
        },
        "attributes": {},
        "state_paths": [],
        "state_types": {}
    })
}

/// A copy of the example hand-over with one change to its interface.
fn changed_handover(change: impl FnOnce(&mut Value)) -> Value {
    let mut value = handover();
    change(&mut value);
    value
}

/// Parse a hand-over's JSON value.
fn parse(value: &Value) -> Handover {
    Handover::parse(&value.to_string()).expect("a readable hand-over")
}

/// Build the component from a hand-over's JSON value.
fn twin_from(value: &Value) -> Result<HeatingCurveTwin, Refusal> {
    HeatingCurveTwin::from_handover(&parse(value))
}

/// The refusal of one changed interface, as a configuration the component declines.
fn refused(change: impl FnOnce(&mut Value)) -> Refusal {
    twin_from(&changed_handover(change)).expect_err("the configuration is refused")
}

/// Assert that a refused configuration carries Python's exception class and names the problem.
fn assert_refusal(change: impl FnOnce(&mut Value), class_name: &str, text: &str) {
    let refusal = refused(change);
    assert_eq!(refusal.class_name, class_name, "{refusal}");
    assert!(refusal.message.contains(text), "{refusal}");
}

/// One call of the step, with the values in the hand-over's input order, into outputs the caller owns.
fn simulate_with(
    twin: &mut HeatingCurveTwin,
    values: &[f64],
    force_convergence: bool,
    outputs: &mut Outputs,
) -> Result<(), Refusal> {
    twin.simulate(Step { timestep: 0, force_convergence }, values, outputs)
}

/// One call of the step with the two inputs in the example hand-over's order.
fn simulate(
    twin: &mut HeatingCurveTwin,
    day_mean: f64,
    raise: f64,
    force_convergence: bool,
    outputs: &mut Outputs,
) -> Result<(), Refusal> {
    simulate_with(twin, &[day_mean, raise], force_convergence, outputs)
}

/// One call of the step into fresh outputs, with the two inputs in the example hand-over's order.
fn step(twin: &mut HeatingCurveTwin, day_mean: f64, raise: f64, force_convergence: bool) -> Result<Outputs, Refusal> {
    let mut outputs = Outputs::new(OUTPUT_NAMES.len());
    simulate(twin, day_mean, raise, force_convergence, &mut outputs)?;
    Ok(outputs)
}

/// A request on the example's floor-heating curve: a 20 °C room, a -7 °C design day and 35 °C design supply.
fn request(day_mean: f64, raise: f64) -> SupplyTemperatureRequest {
    SupplyTemperatureRequest {
        daily_average_outside_temperature_in_celsius: day_mean,
        room_set_temperature_in_celsius: ROOM_IN_CELSIUS,
        room_set_temperature_raise_in_kelvin: raise,
        heating_reference_temperature_in_celsius: DESIGN_DAY_IN_CELSIUS,
        emitter_design: floor_heating(),
    }
}

/// A test emitter whose curve is a straight line: room 20 °C, design day -10 °C, design supply 50 °C, exponent 1.
/// Then `x = (20 - T_day)/30` and the supply is `20 + x * 30 = 40 - T_day`, each degree of cold giving one degree
/// more supply. The design return temperature is not read by the curve; 40 °C is a round filler.
fn linear_curve(day_mean: f64, raise: f64) -> SupplyTemperatureRequest {
    SupplyTemperatureRequest {
        daily_average_outside_temperature_in_celsius: day_mean,
        room_set_temperature_in_celsius: ROOM_IN_CELSIUS,
        room_set_temperature_raise_in_kelvin: raise,
        heating_reference_temperature_in_celsius: -10.0,
        emitter_design: EmitterDesign {
            maximal_supply_temperature_in_celsius: 50.0,
            maximal_return_temperature_in_celsius: 40.0,
            exponent: 1.0,
        },
    }
}

/// Assert that a computed float equals the exact value the law gives, including the sign of a zero.
fn assert_exact(got: f64, expected: f64, what: &str) {
    assert_eq!(got.to_bits(), expected.to_bits(), "{what}: got {got:?}, the law gives {expected:?}");
}

/// A raise applied in the cooling branch, a `<` written as `<=`, or a `max` that drops its first argument on a tie
/// would publish a raised or wrongly floored supply; a NaN or infinite day mean that reached the heating branch
/// would refuse instead of cooling. On a day warmer than the 20 °C room Python's `max(room, 19)` is 20 °C, whatever
/// the raise, and a room below the floor is lifted to the floor.
#[test]
fn the_cooling_branch_publishes_the_room_floored_at_19_and_ignores_the_raise() {
    assert_eq!(MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS, COOLING_FLOOR_IN_CELSIUS);
    for day_mean in [20.5, 25.0, 100.0, 1e300, f64::INFINITY] {
        for raise in [0.0, 3.0, -3.0, f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let got = supply_temperature_set_in_celsius(&request(day_mean, raise)).expect("a cooling day");
            assert_exact(got, ROOM_IN_CELSIUS, &format!("day mean {day_mean:?}, raise {raise:?}"));
        }
    }
    for (room, expected) in [
        (17.5, COOLING_FLOOR_IN_CELSIUS),
        (COOLING_FLOOR_IN_CELSIUS, COOLING_FLOOR_IN_CELSIUS),
        (ROOM_IN_CELSIUS, ROOM_IN_CELSIUS),
    ] {
        let cooling = SupplyTemperatureRequest { room_set_temperature_in_celsius: room, ..request(25.0, 5.0) };
        let got = supply_temperature_set_in_celsius(&cooling).expect("a cooling day");
        assert_exact(got, expected, &format!("max({room}, 19) with a 5 K raise"));
    }
    let mut twin = twin_from(&handover()).expect("builds");
    let outputs = step(&mut twin, 25.0, f64::NAN, false).expect("cooling");
    assert_exact(outputs.values()[0].expect("supply set"), ROOM_IN_CELSIUS, "the component's cooling supply");
    assert_exact(outputs.values()[1].expect("season set"), 0.0, "a warm day is outside the season");
}

/// A curve that does not start at the room set temperature at no load, or misses the emitter's stated design supply
/// at full load, would heat with water that is too hot or too cold at the ends of the season. At no load `x = 0`,
/// at full load (the design day) `x = 1` and `1 ** (1/n) = 1`, whatever the emitter's exponent.
#[test]
fn the_curve_starts_at_the_room_and_reaches_each_emitters_design_supply_at_full_load() {
    for design in [floor_heating(), low_temperature_radiator(), radiator()] {
        let no_load = SupplyTemperatureRequest {
            daily_average_outside_temperature_in_celsius: ROOM_IN_CELSIUS,
            room_set_temperature_in_celsius: ROOM_IN_CELSIUS,
            room_set_temperature_raise_in_kelvin: 0.0,
            heating_reference_temperature_in_celsius: DESIGN_DAY_IN_CELSIUS,
            emitter_design: design,
        };
        let got = supply_temperature_set_in_celsius(&no_load).expect("no load");
        assert_exact(got, ROOM_IN_CELSIUS, "x = 0 gives the room set temperature");
        let full_load =
            SupplyTemperatureRequest { daily_average_outside_temperature_in_celsius: DESIGN_DAY_IN_CELSIUS, ..no_load };
        let got = supply_temperature_set_in_celsius(&full_load).expect("full load");
        assert_exact(got, design.maximal_supply_temperature_in_celsius, "x = 1 gives the design supply");
    }
}

/// An exponent applied to the load fraction instead of its reciprocal, a wrong temperature difference in `x`, or a
/// clamp at the design day would bend a curve that these round numbers make a straight line: with room 20 °C, design
/// day -10 °C, design supply 50 °C and n = 1, `x = (20 - T_day)/30` and the supply is `20 + 30x = 40 - T_day`.
#[test]
fn a_unit_exponent_makes_the_supply_follow_the_day_mean_one_to_one() {
    for (day_mean, expected) in [
        (20.0, 20.0),   // x = 0: no load
        (16.25, 23.75), // x = 3.75/30 = 1/8
        (12.5, 27.5),   // x = 7.5/30 = 1/4
        (5.0, 35.0),    // x = 15/30 = 1/2
        (-2.5, 42.5),   // x = 22.5/30 = 3/4
        (-10.0, 50.0),  // x = 1: full load, the 50 °C design supply
        (-17.5, 57.5),  // x = 37.5/30 = 5/4: colder than the design day, no clamp
        (-40.0, 80.0),  // x = 2
    ] {
        let got = supply_temperature_set_in_celsius(&linear_curve(day_mean, 0.0)).expect("a heating day");
        assert_exact(got, expected, &format!("day mean {day_mean:?}: supply 40 - T_day"));
    }
}

/// An exponent used as `x ** n` instead of Python's `x ** (1 / n)` would give another supply at quarter load. With
/// `x = (20 - 12.5)/30 = 1/4` and a 30 K span, `n = 1` gives 20 + 1/4 * 30 = 27.5 °C, `n = 2` gives
/// `sqrt(1/4) = 1/2` and 35 °C, and `n = 0.5` gives `(1/4) ** 2 = 1/16` and 21.875 °C.
#[test]
fn the_emitter_exponent_raises_the_load_fraction_to_its_reciprocal() {
    for (exponent, lifted_fraction, expected) in [(1.0, 0.25, 27.5), (2.0, 0.5, 35.0), (0.5, 0.0625, 21.875)] {
        let mut curve = linear_curve(12.5, 0.0);
        curve.emitter_design.exponent = exponent;
        assert_exact(0.25_f64.powf(1.0 / exponent), lifted_fraction, "x ** (1/n) at quarter load");
        let got = supply_temperature_set_in_celsius(&curve).expect("a heating day");
        assert_exact(got, expected, &format!("exponent {exponent}: 20 + {lifted_fraction} * 30"));
    }
}

/// A raise that only lifts the design supply, or one applied on a cooling day, would break the curve's two branches.
/// With room 20 °C, design day -10 °C, design supply 50 °C and n = 1, a 5 °C day has `x = 15/30 = 1/2` and a
/// 35 °C supply; a 10 K raise makes the room 30 °C, `x = (30 - 5)/(30 + 10) = 5/8`, and the supply
/// `30 + 5/8 * 20 = 42.5 °C`. A 25 °C cooling day stays at the unraised 20 °C.
#[test]
fn the_raise_lifts_the_room_of_the_heating_branch_only() {
    let without = supply_temperature_set_in_celsius(&linear_curve(5.0, 0.0)).expect("no raise");
    assert_exact(without, 35.0, "20 + 1/2 * 30");
    let with = supply_temperature_set_in_celsius(&linear_curve(5.0, 10.0)).expect("a 10 K raise");
    assert_exact(with, 42.5, "30 + 5/8 * 20");
    let cooling = supply_temperature_set_in_celsius(&linear_curve(25.0, 10.0)).expect("cooling");
    assert_exact(cooling, ROOM_IN_CELSIUS, "a raise is ignored on a cooling day");
}

/// A curve that dips below the room or above its design supply inside the season, that cools the water on a colder
/// day, or that clamps the supply at the design day would break the emitter law. Between the -7 °C design day and
/// the 20 °C room the supply lies between 20 and 35 °C and never rises as the day warms; colder days exceed 35 °C.
#[test]
fn the_supply_rises_monotonically_from_the_room_to_the_design_supply() {
    let mut previous = f64::INFINITY;
    for day_mean in [-7.0, -5.0, 0.0, 5.0, 10.0, 15.0, 19.0, 20.0] {
        let got = supply_temperature_set_in_celsius(&request(day_mean, 0.0)).expect("a heating day");
        assert!(
            (ROOM_IN_CELSIUS..=floor_heating().maximal_supply_temperature_in_celsius).contains(&got),
            "day mean {day_mean}: supply {got}"
        );
        assert!(got <= previous, "a colder day must not cool the supply: day mean {day_mean}");
        previous = got;
    }
    assert_exact(previous, ROOM_IN_CELSIUS, "no load at the room set temperature");
    let full_load = supply_temperature_set_in_celsius(&request(DESIGN_DAY_IN_CELSIUS, 0.0)).expect("the design day");
    assert_exact(full_load, floor_heating().maximal_supply_temperature_in_celsius, "full load");
    for day_mean in [-8.0, -20.0, -100.0] {
        let got = supply_temperature_set_in_celsius(&request(day_mean, 0.0)).expect("a very cold day");
        assert!(got > floor_heating().maximal_supply_temperature_in_celsius, "{day_mean:?} is not clamped: {got}");
    }
}

/// Python adds the load-fraction product to the raised room, `A + x ** (1/n) * (M - A)`. The algebraically equal
/// `M - (1 - x ** (1/n)) * (M - A)` loses one bit on this round case, so an implementation that rearranges the sum
/// would publish one ulp below the law's 30 °C. With A = 20, design day -7, M = 50, n = 1 and a 11 °C day,
/// `x = (20 - 11)/(20 + 7) = 1/3` and the supply is `20 + 1/3 * 30 = 30 °C`. The harness compares the exact bits
/// of its cases live; this test names the order they depend on.
#[test]
fn the_supply_adds_the_load_fraction_product_to_the_room_in_python_order() {
    let curve = SupplyTemperatureRequest {
        daily_average_outside_temperature_in_celsius: 11.0,
        emitter_design: EmitterDesign {
            maximal_supply_temperature_in_celsius: 50.0,
            maximal_return_temperature_in_celsius: 40.0,
            exponent: 1.0,
        },
        ..request(0.0, 0.0)
    };
    let load_fraction = (20.0 - 11.0) / (20.0 - DESIGN_DAY_IN_CELSIUS);
    let rearranged = 50.0 - (1.0 - load_fraction.powf(1.0)) * (50.0 - 20.0);
    assert_ne!(rearranged.to_bits(), 30.0_f64.to_bits(), "the two orders differ on this case");
    let got = supply_temperature_set_in_celsius(&curve).expect("a heating day");
    assert_exact(got, 30.0, "Python's A + p * (M - A)");
}

/// A clamp on a very cold day, or a cooling branch taken for `-inf`, would hide that Python's law is unbounded
/// there. `-inf` gives `x = +inf` and a `+inf` supply; a finite but huge cold day gives a finite supply far above
/// the 35 °C design point (`x ≈ 3.7e298`, `x ** (1/1.1) ≈ 2.7e271`, so the supply is of order 1e272); `+inf` and
/// a huge warm day take the cooling branch and give the 20 °C room.
#[test]
fn an_infinite_or_huge_day_mean_takes_the_cooling_or_unbounded_heating_branch() {
    let minus_infinity = supply_temperature_set_in_celsius(&request(f64::NEG_INFINITY, 0.0)).expect("a very cold day");
    assert!(
        minus_infinity.is_infinite() && minus_infinity.is_sign_positive(),
        "x = +inf, so the supply is +inf: {minus_infinity}"
    );
    let huge_cold = supply_temperature_set_in_celsius(&request(-1e300, 0.0)).expect("a very cold day");
    assert!(huge_cold.is_finite() && huge_cold > 1e250, "finite and not clamped: {huge_cold}");
    let colder = supply_temperature_set_in_celsius(&request(-1e100, 0.0)).expect("a cold day");
    assert!(huge_cold > colder, "the supply grows with the day's cold: {huge_cold} <= {colder}");
    for day_mean in [f64::INFINITY, 1e300] {
        let got = supply_temperature_set_in_celsius(&request(day_mean, 0.0)).expect("a warm day");
        assert_exact(got, ROOM_IN_CELSIUS, &format!("day mean {day_mean:?} cools"));
    }
}

/// A `-0.0`, `0.0` or subnormal day mean that took the cooling branch, or was refused as a NaN, would break the
/// heating season's warm edge. All three are colder than the 20 °C room, so `x ≈ 20/27` and the supply lies between
/// the room and the 35 °C design supply; the sign of a zero changes neither the branch nor the value.
#[test]
fn a_signed_zero_or_subnormal_day_mean_takes_the_heating_branch() {
    for day_mean in [f64::from_bits(1), -0.0, 0.0] {
        let got = supply_temperature_set_in_celsius(&request(day_mean, 0.0)).expect("a heating day");
        assert!(
            got > ROOM_IN_CELSIUS && got < floor_heating().maximal_supply_temperature_in_celsius,
            "day mean {day_mean:?}: supply {got}"
        );
        assert!(
            is_heating_season(&HeatingSeasonRequest {
                daily_average_outside_temperature_in_celsius: day_mean,
                heating_threshold_in_celsius: THRESHOLD_IN_CELSIUS,
            }),
            "day mean {day_mean:?} is in the season"
        );
    }
    let negative_zero = supply_temperature_set_in_celsius(&request(-0.0, 0.0)).expect("-0.0");
    let positive_zero = supply_temperature_set_in_celsius(&request(0.0, 0.0)).expect("0.0");
    assert_exact(negative_zero, positive_zero, "20 - (-0.0) and 20 - 0.0 are the same");
}

/// Writing `raised <= design_day` for Python's negated `>` would let a NaN raise, room or design day through to the
/// load fraction; dropping the check would divide by zero at the design day. The step must refuse with Python's
/// class before it sets either output, including the season it computes afterwards.
#[test]
fn the_first_refusal_rejects_a_raised_room_not_warmer_than_the_design_day() {
    for (raise, why) in [
        (-27.0, "a raised room exactly on the -7 °C design day"),
        (-28.0, "a raised room below the design day"),
        (f64::NAN, "a NaN raise"),
        (f64::NEG_INFINITY, "an infinitely negative raise"),
    ] {
        let refusal = supply_temperature_set_in_celsius(&request(5.0, raise)).expect_err(why);
        assert_eq!(refusal.class_name, "ValueError", "{why}: {refusal}");
        assert!(refusal.message.contains("design day"), "{why}: {refusal}");
        assert!(refusal.message.contains("must be warmer"), "{why}: {refusal}");
    }
    for (field, curve) in [
        ("a NaN room", SupplyTemperatureRequest { room_set_temperature_in_celsius: f64::NAN, ..request(5.0, 0.0) }),
        (
            "a NaN design day",
            SupplyTemperatureRequest { heating_reference_temperature_in_celsius: f64::NAN, ..request(5.0, 0.0) },
        ),
    ] {
        let refusal = supply_temperature_set_in_celsius(&curve).expect_err(field);
        assert_eq!(refusal.class_name, "ValueError", "{field}: {refusal}");
        assert!(refusal.message.contains("design day"), "{field}: {refusal}");
    }
    let mut twin = twin_from(&handover()).expect("builds");
    let mut outputs = Outputs::new(OUTPUT_NAMES.len());
    let refusal = simulate(&mut twin, 5.0, -28.0, false, &mut outputs).expect_err("a refused step");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(outputs.values().iter().all(Option::is_none), "the step sets neither output before it refuses");
}

/// Writing `load_fraction < 0.0` for Python's negated `>=` would publish a NaN supply for a NaN day mean or an
/// infinite raise; dropping the check would accept a negative load fraction. The refusal names the fraction and the
/// day mean a caller can act on. With a 19 °C day and a -2 K raise the room is 18 °C and
/// `x = (18 - 19)/(18 + 7) = -1/25 = -0.04`.
#[test]
fn the_second_refusal_rejects_a_negative_or_nan_load_fraction() {
    let refusal = supply_temperature_set_in_celsius(&request(19.0, -2.0)).expect_err("a negative load fraction");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains("load fraction must be at least 0"), "{refusal}");
    assert!(refusal.message.contains("got -0.04"), "{refusal}");
    for (day_mean, raise, what) in [(f64::NAN, 0.0, "a NaN day mean"), (5.0, f64::INFINITY, "an infinite raise")] {
        // x is NaN: the numerator is NaN, or inf/inf from an infinitely raised room.
        let refusal = supply_temperature_set_in_celsius(&request(day_mean, raise)).expect_err(what);
        assert_eq!(refusal.class_name, "ValueError", "{what}: {refusal}");
        assert!(refusal.message.contains("got nan"), "{what}: {refusal}");
    }
    let mut twin = twin_from(&handover()).expect("builds");
    let mut outputs = Outputs::new(OUTPUT_NAMES.len());
    let refusal = simulate(&mut twin, f64::NAN, 0.0, false, &mut outputs).expect_err("a NaN day mean");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(outputs.values().iter().all(Option::is_none), "the season stays unset too");
}

/// A threshold compared with `<` instead of `<=` would switch the season off on the threshold day; a NaN day mean
/// or threshold is outside the season; and the season follows the 18 °C threshold, not the 20 °C room of the curve
/// or the energy manager's raise.
#[test]
fn is_heating_season_includes_the_threshold_day_and_excludes_a_nan() {
    let at = |day_mean, heating_threshold_in_celsius| HeatingSeasonRequest {
        daily_average_outside_temperature_in_celsius: day_mean,
        heating_threshold_in_celsius,
    };
    for day_mean in [f64::NEG_INFINITY, -1e300, -0.0, 0.0, f64::from_bits(1), 17.9, 18.0] {
        assert!(is_heating_season(&at(day_mean, THRESHOLD_IN_CELSIUS)), "day mean {day_mean:?} is in the season");
    }
    for day_mean in [18.1, 19.0, 25.0, 1e300, f64::INFINITY, f64::NAN] {
        assert!(!is_heating_season(&at(day_mean, THRESHOLD_IN_CELSIUS)), "day mean {day_mean:?} is outside it");
    }
    assert!(!is_heating_season(&at(0.0, f64::NAN)), "a NaN threshold compares false");

    let mut twin = twin_from(&handover()).expect("builds");
    let at_threshold = step(&mut twin, 18.0, 3.0, false).expect("a free pass");
    assert_exact(at_threshold.values()[1].expect("season set"), 1.0, "the threshold day, even with a raise");
    let above_threshold = step(&mut twin, 18.1, 0.0, false).expect("a free pass");
    assert_exact(above_threshold.values()[1].expect("season set"), 0.0, "above the threshold");
    let supply = above_threshold.values()[0].expect("supply set");
    assert!(
        supply > ROOM_IN_CELSIUS && supply < floor_heating().maximal_supply_temperature_in_celsius,
        "18.1 °C still takes the heating branch: {supply}"
    );
}

/// A forced pass that computed anyway would overwrite the outputs of the last free pass (here 20 °C / season off),
/// and a free pass that published only one output would leave the other stale. At the -7 °C design day `x = 1`, so
/// the supply is the floor heating's 35 °C and the season 1.0. The curve holds no state at all.
#[test]
fn forced_passes_set_nothing_and_free_passes_set_both() {
    let mut twin = twin_from(&handover()).expect("builds");
    let forced = step(&mut twin, f64::NAN, f64::NAN, true).expect("a forced pass refuses nothing");
    assert!(forced.values().iter().all(Option::is_none), "a forced pass publishes nothing");

    let mut outputs = Outputs::new(OUTPUT_NAMES.len());
    simulate(&mut twin, 25.0, 0.0, false, &mut outputs).expect("a free cooling pass");
    simulate(&mut twin, f64::NAN, f64::NAN, true, &mut outputs).expect("a forced pass");
    assert_exact(outputs.values()[0].expect("supply set"), ROOM_IN_CELSIUS, "the last free pass's supply");
    assert_exact(outputs.values()[1].expect("season set"), 0.0, "the last free pass's season");

    let free = step(&mut twin, DESIGN_DAY_IN_CELSIUS, 0.0, false).expect("a free pass");
    assert_exact(free.values()[0].expect("supply set"), 35.0, "full load");
    assert_exact(free.values()[1].expect("season set"), 1.0, "a cold day is in the season");

    assert!(twin.get_state().is_empty());
    twin.save_state();
    twin.restore_state();
    twin.set_state("state.no_such_field", &StateValue::Float(1.0)).expect("unknown paths are ignored");
    assert!(twin.get_state().is_empty());
}

/// An unconnected raise read from the value list instead of as Python's 0.0 would lift the supply on a day without
/// an energy manager: the 5 K left in the value list must change nothing on any branch or in the season, and the
/// design day still gives the floor heating's 35 °C design supply.
#[test]
fn an_unconnected_raise_reads_zero() {
    let unconnected = changed_handover(|value| value["connected_inputs"] = json!([true, false]));
    let mut unconnected = twin_from(&unconnected).expect("builds");
    let mut connected = twin_from(&handover()).expect("builds");
    for day_mean in [DESIGN_DAY_IN_CELSIUS, 5.0, 18.0, 25.0] {
        let without_manager = step(&mut unconnected, day_mean, 5.0, false).expect("free pass");
        let with_zero_raise = step(&mut connected, day_mean, 0.0, false).expect("free pass");
        assert_eq!(without_manager.values(), with_zero_raise.values(), "day mean {day_mean}");
    }
    let full_load = step(&mut unconnected, DESIGN_DAY_IN_CELSIUS, 5.0, false).expect("free pass");
    assert_exact(full_load.values()[0].expect("supply set"), 35.0, "full load without a manager");
}

/// An unconnected day mean read from the value list instead of as Python's 0.0 would draw the curve for another
/// day: the 25 °C left in the value list is ignored, and the supply of a 0 °C day lies between the 20 °C room and
/// the 35 °C design supply while 0 °C stays inside the 18 °C heating season.
#[test]
fn an_unconnected_day_mean_reads_zero() {
    let unconnected = changed_handover(|value| value["connected_inputs"] = json!([false, true]));
    let mut unconnected = twin_from(&unconnected).expect("builds");
    let outputs = step(&mut unconnected, 25.0, 0.0, false).expect("free pass");
    let supply = outputs.values()[0].expect("supply set");
    assert!(
        supply > ROOM_IN_CELSIUS && supply < floor_heating().maximal_supply_temperature_in_celsius,
        "a 0 °C day's supply: {supply}"
    );
    assert_exact(outputs.values()[1].expect("season set"), 1.0, "0 °C is below the 18 °C threshold");
}

/// A configuration read from Python's prepared values instead of its interface would draw another emitter's curve,
/// with another room, design day, season or step length. Each derived value must be the one the hand-over's config
/// states, and a step must follow that configuration's law: at no load the supply is the room, at full load it is
/// the emitter's design supply, on a 25 °C day it is `max(room, 19 °C)`, and a 3 K raise lifts a mild day's supply.
#[test]
fn the_constructor_derives_its_temperatures_emitter_and_step_length_from_the_configuration() {
    let cases: &[ExpectedConstruction] = &[
        ExpectedConstruction {
            name: "floor",
            emitter: HeatDistributionSystemType::FloorHeating.value(),
            threshold: 18.0,
            design_day: -7.0,
            room: 20.0,
            design_point: floor_heating(),
            seconds_per_timestep: 900,
        },
        ExpectedConstruction {
            name: "radiator",
            emitter: HeatDistributionSystemType::Radiator.value(),
            threshold: 20.0,
            design_day: -14.0,
            room: 20.0,
            design_point: radiator(),
            seconds_per_timestep: 60,
        },
        ExpectedConstruction {
            name: "low_temperature_radiator",
            emitter: HeatDistributionSystemType::LowTemperatureRadiator.value(),
            threshold: 16.0,
            design_day: -10.0,
            room: 22.0,
            design_point: low_temperature_radiator(),
            seconds_per_timestep: 900,
        },
        ExpectedConstruction {
            name: "room_below_cooling_floor",
            emitter: HeatDistributionSystemType::Radiator.value(),
            threshold: 16.0,
            design_day: -12.0,
            room: 17.5,
            design_point: radiator(),
            seconds_per_timestep: 900,
        },
    ];
    for case in cases {
        let value = changed_handover(|handover| {
            handover["config"][THRESHOLD_FIELD] = json!(case.threshold);
            handover["config"][EMITTER_FIELD] = json!(case.emitter);
            handover["config"][DESIGN_DAY_FIELD] = json!(case.design_day);
            handover["config"][ROOM_FIELD] = json!(case.room);
            handover["seconds_per_timestep"] = json!(case.seconds_per_timestep);
            handover["simulation_parameters"]["seconds_per_timestep"] = json!(case.seconds_per_timestep);
        });
        let emitter_type = HeatDistributionSystemType::from_wire(case.emitter).expect("a known emitter");
        assert_eq!(EmitterDesign::for_type(emitter_type), case.design_point, "{} design point", case.name);
        let mut twin = twin_from(&value).expect(case.name);
        assert_eq!(twin.config().heat_distribution_system_type, emitter_type, "{} emitter", case.name);
        assert_eq!(twin.config().set_heating_threshold_outside_temperature_in_celsius, case.threshold);
        assert_eq!(twin.config().heating_reference_temperature_in_celsius, case.design_day);
        assert_eq!(twin.config().set_heating_temperature_for_building_in_celsius, case.room);
        assert_exact(twin.heating_threshold_in_celsius, case.threshold, &format!("{} threshold", case.name));
        assert_exact(
            twin.heating_reference_temperature_in_celsius,
            case.design_day,
            &format!("{} design day", case.name),
        );
        assert_exact(twin.room_set_temperature_in_celsius, case.room, &format!("{} room", case.name));
        assert_eq!(twin.emitter_design, case.design_point, "{} emitter design", case.name);
        assert_eq!(
            twin.simulation_parameters().seconds_per_timestep,
            case.seconds_per_timestep,
            "{} step length",
            case.name
        );

        let no_load = step(&mut twin, case.room, 0.0, false).expect(case.name);
        assert_exact(no_load.values()[0].expect("supply set"), case.room, &format!("{} no load", case.name));
        let season_at_no_load = if case.room <= case.threshold { 1.0 } else { 0.0 };
        assert_exact(no_load.values()[1].expect("season set"), season_at_no_load, &format!("{} season", case.name));
        let full_load = step(&mut twin, case.design_day, 0.0, false).expect(case.name);
        assert_exact(
            full_load.values()[0].expect("supply set"),
            case.design_point.maximal_supply_temperature_in_celsius,
            &format!("{} full load", case.name),
        );
        assert_exact(full_load.values()[1].expect("season set"), 1.0, &format!("{} full-load season", case.name));
        let cooling = step(&mut twin, 25.0, 0.0, false).expect(case.name);
        assert_exact(
            cooling.values()[0].expect("supply set"),
            case.room.max(COOLING_FLOOR_IN_CELSIUS),
            &format!("{} cooling", case.name),
        );
        let mild = step(&mut twin, 5.0, 0.0, false).expect(case.name);
        let raised = step(&mut twin, 5.0, 3.0, false).expect(case.name);
        assert!(raised.values()[0].expect("supply set") > mild.values()[0].expect("supply set"), "{} raise", case.name);
    }
}

/// Strict JSON writes a non-finite float as `null`; a defaulted or unchecked temperature would silently put every
/// day outside (or inside) the season, and a refusal without the field's name or Python's class would leave a
/// caller guessing. Python checks threshold, design day, room in that order, so the first non-finite field is named.
#[test]
fn every_non_finite_temperature_is_refused_with_its_field_name() {
    for field in [THRESHOLD_FIELD, DESIGN_DAY_FIELD, ROOM_FIELD] {
        let refusal = refused(|handover| handover["config"][field] = json!(null));
        assert_eq!(refusal.class_name, "ValueError", "{field}: {refusal}");
        assert!(refusal.message.contains(field), "{field}: {refusal}");
        assert!(refusal.message.contains("finite temperature"), "{field}: {refusal}");
        assert!(refusal.message.contains("got nan"), "{field}: {refusal}");
    }
    let both = refused(|handover| {
        for field in [THRESHOLD_FIELD, DESIGN_DAY_FIELD, ROOM_FIELD] {
            handover["config"][field] = json!(null);
        }
    });
    assert!(both.message.contains(THRESHOLD_FIELD), "the threshold is checked first: {both}");
    let design_day_and_room = refused(|handover| {
        for field in [DESIGN_DAY_FIELD, ROOM_FIELD] {
            handover["config"][field] = json!(null);
        }
    });
    assert!(
        design_day_and_room.message.contains(DESIGN_DAY_FIELD),
        "the design day precedes the room: {design_day_and_room}"
    );
    assert!(
        !design_day_and_room.message.contains("design day must be colder"),
        "the finite check precedes the design-day check: {design_day_and_room}"
    );
}

/// A design day at or above the room set temperature would make the curve divide by zero or rise without bound; a
/// refusal that names neither temperature, or uses another exception class, would leave a caller unable to correct
/// the configuration. A design day colder than the room is accepted.
#[test]
fn a_design_day_not_colder_than_the_room_is_refused() {
    for design_day in [20.0, 21.0] {
        let refusal = refused(|handover| handover["config"][DESIGN_DAY_FIELD] = json!(design_day));
        assert_eq!(refusal.class_name, "ValueError", "{refusal}");
        assert!(refusal.message.contains("design day must be colder"), "{refusal}");
        assert!(refusal.message.contains(&format!("{design_day:?} °C")), "{refusal}");
        assert!(refusal.message.contains("20.0 °C"), "the room is named: {refusal}");
    }
    twin_from(&changed_handover(|handover| handover["config"][DESIGN_DAY_FIELD] = json!(-7.0)))
        .expect("a colder design day builds");
}

/// A whole component's run parameters are part of its interface; a hand-over written for a twin of the step is not,
/// and a refusal that did not name `simulation_parameters` would leave the caller guessing which field to add.
#[test]
fn a_handover_without_simulation_parameters_is_refused() {
    assert_refusal(
        |handover| {
            handover.as_object_mut().expect("handover").remove("simulation_parameters");
        },
        "ValueError",
        "carries no simulation_parameters",
    );
}

/// Inputs or outputs bound by position instead of by name would swap the raise with the day mean, or the supply with
/// the season; a hand-over missing any of the four ports must be refused with Python's class and the port's name.
#[test]
fn the_component_binds_its_ports_by_name_and_refuses_a_missing_one() {
    let parsed = parse(&handover());
    let inputs = HeatingCurveInputs::bind(&parsed).expect("binds");
    let outputs = HeatingCurveOutputs::bind(&parsed).expect("binds");
    assert_eq!(inputs.daily_average_outside_temperature.name, INPUT_NAMES[0]);
    assert_eq!(inputs.building_temperature_modifier.name, INPUT_NAMES[1]);
    assert_eq!(outputs.supply_temperature_set.name, OUTPUT_NAMES[0]);
    assert_eq!(outputs.heating_season.name, OUTPUT_NAMES[1]);

    // The lists may come in another order. Reading [3.0, -7.0] as [raise, day mean] gives a 23 °C room, x = 1 on
    // the -7 °C design day and hence 35 °C; the season output comes first and reads 1.0.
    let reordered = changed_handover(|handover| {
        handover["input_names"] = json!([INPUT_NAMES[1], INPUT_NAMES[0]]);
        handover["output_names"] = json!([OUTPUT_NAMES[1], OUTPUT_NAMES[0]]);
    });
    let mut twin = twin_from(&reordered).expect("builds");
    let mut swapped = Outputs::new(OUTPUT_NAMES.len());
    simulate_with(&mut twin, &[3.0, DESIGN_DAY_IN_CELSIUS], false, &mut swapped).expect("a free pass");
    assert_exact(swapped.values()[0].expect("season set"), 1.0, "the season is bound by name");
    assert_exact(swapped.values()[1].expect("supply set"), 35.0, "the supply is bound by name");

    let missing_input = changed_handover(|handover| {
        handover["input_names"] = json!([INPUT_NAMES[0]]);
        handover["connected_inputs"] = json!([true]);
    });
    let refusal = twin_from(&missing_input).expect_err("a missing input");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains(INPUT_NAMES[1]), "{refusal}");
    let missing_output = changed_handover(|handover| handover["output_names"] = json!([OUTPUT_NAMES[0]]));
    let refusal = twin_from(&missing_output).expect_err("a missing output");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains(OUTPUT_NAMES[1]), "{refusal}");
}
