//! Unit tests of what the heating curve component ports beyond the component harness: both branches of the supply
//! temperature, both refusals, the season at the threshold, the cooling floor's `max`, the bits of recorded
//! operating points, the forced pass that publishes nothing, an unconnected raise, the values the constructor derives
//! from two or more configurations against Python, and every refusal of a configuration.
//!
//! The expected floats are recorded from `HeatingCurveController` in Python and compared by their bits. The hand-over
//! is the whole component's interface: a realized configuration, the run's simulation parameters and its ports.

use hisim_twin::{Handover, Outputs, Refusal, StateValue, Step, Twin};
use serde_json::{json, Value};

use crate::config::{HeatDistributionSystemType, DESIGN_DAY_FIELD, EMITTER_FIELD, ROOM_FIELD, THRESHOLD_FIELD};
use crate::heating_curve::{
    is_heating_season, supply_temperature_set_in_celsius, EmitterDesign, HeatingSeasonRequest,
    SupplyTemperatureRequest, MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS,
};
use crate::ports::{HeatingCurveInputs, HeatingCurveOutputs};
use crate::HeatingCurveTwin;

/// The example hand-over's inputs, in the order the component receives their values.
const INPUT_NAMES: [&str; 2] = ["DailyAverageOutsideTemperature", "BuildingTemperatureModifierInKelvin"];
/// The example hand-over's outputs, in the order the component answers.
const OUTPUT_NAMES: [&str; 2] = ["SpaceHeatingSupplyTemperatureSetInCelsius", "HeatingSeason"];

/// One configuration's constructor values and its step's supply, as Python computes them.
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
    /// Python's supply temperature on a 5 °C day with no raise, in °C.
    supply_at_five_celsius: f64,
    /// The run's step length, in s.
    seconds_per_timestep: i64,
}

/// The floor-heating design point of the recorded hand-over: 35/28 °C with exponent 1.1.
fn floor_heating() -> EmitterDesign {
    EmitterDesign {
        maximal_supply_temperature_in_celsius: 35.0,
        maximal_return_temperature_in_celsius: 28.0,
        exponent: 1.1,
    }
}

/// A strict-JSON whole hand-over of a 900 s floor-heating curve, in `/task/handover_example.json`'s shape.
fn handover() -> Value {
    json!({
        "twin": "heating_curve",
        "class": "hisim.components.heating_curve.HeatingCurveController",
        "component_name": "HeatingCurveController",
        "config_class": "hisim.components.heating_curve.HeatingCurveControllerConfig",
        "config": {
            "component_id": {"name": "HeatingCurveController", "building": null, "unit": null},
            "set_heating_threshold_outside_temperature_in_celsius": 18.0,
            "heat_distribution_system_type": "FLOORHEATING",
            "heating_reference_temperature_in_celsius": -7.0,
            "set_heating_temperature_for_building_in_celsius": 20.0
        },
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

/// One call of the step with the two inputs in the hand-over's order.
fn step(twin: &mut HeatingCurveTwin, day_mean: f64, raise: f64, force_convergence: bool) -> Result<Outputs, Refusal> {
    let mut outputs = Outputs::new(OUTPUT_NAMES.len());
    twin.simulate(Step { timestep: 0, force_convergence }, &[day_mean, raise], &mut outputs)?;
    Ok(outputs)
}

/// A free pass on the floor-heating curve of the recorded hand-over.
fn request(day_mean: f64, raise: f64) -> SupplyTemperatureRequest {
    SupplyTemperatureRequest {
        daily_average_outside_temperature_in_celsius: day_mean,
        room_set_temperature_in_celsius: 20.0,
        room_set_temperature_raise_in_kelvin: raise,
        heating_reference_temperature_in_celsius: -7.0,
        emitter_design: floor_heating(),
    }
}

/// Assert that a computed float has Python's exact bits, including the sign of a zero.
fn assert_bits(got: f64, expected: f64, what: &str) {
    assert_eq!(got.to_bits(), expected.to_bits(), "{what}: got {got:?}, Python gave {expected:?}");
}

/// A cooling day after the cooling branch, or a raise used there, would publish 19 °C or a NaN instead of the room
/// set temperature; Python checks `room < day_mean` first and ignores the raise in that branch.
#[test]
fn the_cooling_branch_uses_python_max_and_ignores_the_raise() {
    assert_bits(
        supply_temperature_set_in_celsius(&request(25.0, f64::NAN)).expect("cooling"),
        20.0,
        "a NaN raise on a cooling day",
    );
    assert_bits(
        supply_temperature_set_in_celsius(&request(f64::INFINITY, f64::NAN)).expect("cooling"),
        20.0,
        "an infinite day mean",
    );
    let below_floor = SupplyTemperatureRequest {
        room_set_temperature_in_celsius: 17.5,
        emitter_design: EmitterDesign {
            maximal_supply_temperature_in_celsius: 70.0,
            maximal_return_temperature_in_celsius: 55.0,
            exponent: 1.3,
        },
        heating_reference_temperature_in_celsius: -12.0,
        ..request(25.0, 3.0)
    };
    assert_bits(
        supply_temperature_set_in_celsius(&below_floor).expect("cooling"),
        MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS,
        "a room below the cooling floor",
    );
    let at_floor = SupplyTemperatureRequest {
        room_set_temperature_in_celsius: MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS,
        ..request(25.0, 0.0)
    };
    assert_bits(
        supply_temperature_set_in_celsius(&at_floor).expect("cooling"),
        MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS,
        "a room at the cooling floor, Python's max on a tie",
    );
    let mut twin = twin_from(&handover()).expect("builds");
    let outputs = step(&mut twin, 25.0, f64::NAN, false).expect("cooling");
    assert_bits(outputs.values()[0].expect("supply set"), 20.0, "the component's cooling supply");
    assert_bits(outputs.values()[1].expect("season set"), 0.0, "the component's cooling season");
}

/// A difference in the order of the load fraction, the exponent or the multiply would show in the last bits; a
/// clamp of an infinite or huge day mean would show as a finite supply.
#[test]
fn the_heating_branch_matches_python_to_the_bit() {
    let cases: &[(f64, f64, f64)] = &[
        (5.0, 0.0, 28.79073817878373),
        (16.044913194444444, 0.0, 22.6164990556365),
        (4.221909722222223, 0.0, 29.204323419386903),
        (-4.024618055555556, 0.0, 33.48943435046474),
        (5.0, 2.5, 30.275758611603166),
        (18.0, 0.0, 21.4077161914983),
        (19.0, 0.0, 20.749637793107812),
        (-7.0, 0.0, 35.0),
        (-f64::INFINITY, 0.0, f64::INFINITY),
        (-1e300, 0.0, 4.000591434161572e+272),
    ];
    for (day_mean, raise, expected) in cases {
        let got = supply_temperature_set_in_celsius(&request(*day_mean, *raise)).expect("heating");
        assert_bits(got, *expected, &format!("day mean {day_mean:?}, raise {raise:?}"));
    }

    // Another emitter and another raised room: a low-temperature radiator with a 3 K raise, and a radiator on its
    // own design day, where the supply is exactly its design supply temperature.
    let low_temperature_radiator = SupplyTemperatureRequest {
        daily_average_outside_temperature_in_celsius: 0.0,
        room_set_temperature_in_celsius: 22.0,
        room_set_temperature_raise_in_kelvin: 3.0,
        heating_reference_temperature_in_celsius: -10.0,
        emitter_design: EmitterDesign {
            maximal_supply_temperature_in_celsius: 55.0,
            maximal_return_temperature_in_celsius: 45.0,
            exponent: 1.2,
        },
    };
    assert_bits(
        supply_temperature_set_in_celsius(&low_temperature_radiator).expect("heating"),
        47.66459128011178,
        "a low-temperature radiator with a raise",
    );
    let radiator_at_design_day = SupplyTemperatureRequest {
        daily_average_outside_temperature_in_celsius: -14.0,
        heating_reference_temperature_in_celsius: -14.0,
        emitter_design: EmitterDesign {
            maximal_supply_temperature_in_celsius: 70.0,
            maximal_return_temperature_in_celsius: 55.0,
            exponent: 1.3,
        },
        ..request(0.0, 0.0)
    };
    assert_bits(
        supply_temperature_set_in_celsius(&radiator_at_design_day).expect("heating"),
        70.0,
        "a radiator on its design day",
    );
}

/// Writing `raised <= design_day` instead of Python's `not raised > design_day` would let a NaN raise through to
/// the load fraction; a missing check would divide by zero at the design day.
#[test]
fn the_first_refusal_rejects_a_raised_room_not_warmer_than_the_design_day() {
    for (raise, why) in [
        (-27.0, "raised room exactly on the design day"),
        (-28.0, "raised room below the design day"),
        (f64::NAN, "a NaN raise"),
        (f64::NEG_INFINITY, "an infinite negative raise"),
    ] {
        let refusal = supply_temperature_set_in_celsius(&request(5.0, raise)).expect_err(why);
        assert_eq!(refusal.class_name, "ValueError", "{why}");
        assert!(refusal.message.contains("design day"), "{why}: {refusal}");
    }
    // The step refuses before it sets either output, including the season it would compute afterwards.
    let mut twin = twin_from(&handover()).expect("builds");
    let refusal = step(&mut twin, 5.0, -28.0, false).expect_err("refused");
    assert_eq!(refusal.class_name, "ValueError");
}

/// Writing `load_fraction < 0.0` instead of Python's `not load_fraction >= 0.0` would publish a NaN supply for a
/// NaN day mean; raising it at all would keep a negative load fraction from being refused.
#[test]
fn the_second_refusal_rejects_a_negative_or_nan_load_fraction() {
    let refusal = supply_temperature_set_in_celsius(&request(19.0, -2.0)).expect_err("a negative load fraction");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("load fraction"), "{refusal}");

    let refusal = supply_temperature_set_in_celsius(&request(f64::NAN, 0.0)).expect_err("a NaN load fraction");
    assert_eq!(refusal.class_name, "ValueError");
    let mut twin = twin_from(&handover()).expect("builds");
    let refusal = step(&mut twin, f64::NAN, 0.0, false).expect_err("refused");
    assert_eq!(refusal.class_name, "ValueError");
}

/// A threshold compared with `<` instead of `<=` would switch the season off on the threshold day itself, and a
/// NaN day mean is outside the season when the season is asked on its own.
#[test]
fn is_heating_season_includes_the_threshold_day() {
    let at = |day_mean| HeatingSeasonRequest {
        daily_average_outside_temperature_in_celsius: day_mean,
        heating_threshold_in_celsius: 18.0,
    };
    assert!(is_heating_season(&at(18.0)), "the threshold day is in the season");
    assert!(is_heating_season(&at(17.9)));
    assert!(is_heating_season(&at(f64::NEG_INFINITY)));
    assert!(!is_heating_season(&at(18.1)));
    assert!(!is_heating_season(&at(f64::NAN)));

    let mut twin = twin_from(&handover()).expect("builds");
    let outputs = step(&mut twin, 18.0, 0.0, false).expect("free pass");
    assert_bits(outputs.values()[1].expect("season set"), 1.0, "the season at the threshold");
    assert_bits(outputs.values()[0].expect("supply set"), 21.4077161914983, "the supply at the threshold");
}

/// A forced pass that computed anyway would overwrite the outputs of the last free pass, and one that published
/// only one output would leave the other stale; a free pass sets both, and the curve holds no state at all.
#[test]
fn forced_passes_set_nothing_and_free_passes_set_both() {
    let mut twin = twin_from(&handover()).expect("builds");
    let forced = step(&mut twin, f64::NAN, f64::NAN, true).expect("a forced pass refuses nothing");
    assert!(forced.values().iter().all(Option::is_none), "a forced pass publishes nothing");
    assert!(twin.get_state().is_empty());
    twin.save_state();
    twin.restore_state();
    twin.set_state("state.no_such_field", &StateValue::Float(1.0)).expect("unknown paths are ignored");
    assert!(twin.get_state().is_empty());

    let free = step(&mut twin, 5.0, 0.0, false).expect("free pass");
    assert_bits(free.values()[0].expect("supply set"), 28.79073817878373, "the free supply");
    assert_bits(free.values()[1].expect("season set"), 1.0, "the free season");
}

/// An unconnected raise read from the value list instead of as Python's 0.0 would lift the supply temperature on
/// a day without an energy manager.
#[test]
fn an_unconnected_raise_reads_zero() {
    let unconnected = changed_handover(|value| value["connected_inputs"] = json!([true, false]));
    let mut unconnected = twin_from(&unconnected).expect("builds");
    let mut connected = twin_from(&handover()).expect("builds");
    let without_manager = step(&mut unconnected, 5.0, 5.0, false).expect("free pass");
    let with_zero_raise = step(&mut connected, 5.0, 0.0, false).expect("free pass");
    assert_eq!(without_manager.values(), with_zero_raise.values());
}

/// A configuration read from Python's prepared values instead of its interface would draw the curve for another
/// emitter; the values below are recorded from `HeatingCurveController.__init__` and `i_prepare_simulation`.
#[test]
fn the_constructor_derives_the_values_python_computes() {
    let cases: &[ExpectedConstruction] = &[
        ExpectedConstruction {
            name: "floor",
            emitter: "FLOORHEATING",
            threshold: 18.0,
            design_day: -7.0,
            room: 20.0,
            design_point: floor_heating(),
            supply_at_five_celsius: 28.79073817878373,
            seconds_per_timestep: 900,
        },
        ExpectedConstruction {
            name: "radiator",
            emitter: "RADIATOR",
            threshold: 20.0,
            design_day: -14.0,
            room: 20.0,
            design_point: EmitterDesign {
                maximal_supply_temperature_in_celsius: 70.0,
                maximal_return_temperature_in_celsius: 55.0,
                exponent: 1.3,
            },
            supply_at_five_celsius: 46.643721338551444,
            seconds_per_timestep: 60,
        },
        ExpectedConstruction {
            name: "low_temperature_radiator",
            emitter: "LOW_TEMPERATURE_RADIATOR",
            threshold: 16.0,
            design_day: -10.0,
            room: 22.0,
            design_point: EmitterDesign {
                maximal_supply_temperature_in_celsius: 55.0,
                maximal_return_temperature_in_celsius: 45.0,
                exponent: 1.2,
            },
            supply_at_five_celsius: 41.48033371407283,
            seconds_per_timestep: 900,
        },
        ExpectedConstruction {
            name: "room_below_cooling_floor",
            emitter: "RADIATOR",
            threshold: 16.0,
            design_day: -12.0,
            room: 17.5,
            design_point: EmitterDesign {
                maximal_supply_temperature_in_celsius: 70.0,
                maximal_return_temperature_in_celsius: 55.0,
                exponent: 1.3,
            },
            supply_at_five_celsius: 44.620888704531126,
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
        let mut twin = twin_from(&value).expect(case.name);
        assert_bits(twin.heating_threshold_in_celsius, case.threshold, &format!("{} threshold", case.name));
        assert_bits(
            twin.heating_reference_temperature_in_celsius,
            case.design_day,
            &format!("{} design day", case.name),
        );
        assert_bits(twin.room_set_temperature_in_celsius, case.room, &format!("{} room", case.name));
        assert_eq!(twin.emitter_design, case.design_point, "{} emitter design", case.name);
        assert_eq!(
            twin.simulation_parameters().seconds_per_timestep,
            case.seconds_per_timestep,
            "{} step length",
            case.name
        );
        let outputs = step(&mut twin, 5.0, 0.0, false).expect(case.name);
        assert_bits(
            outputs.values()[0].expect("supply set"),
            case.supply_at_five_celsius,
            &format!("{} supply", case.name),
        );
        assert_bits(outputs.values()[1].expect("season set"), 1.0, &format!("{} season", case.name));
    }
}

/// A numeric field Python's `float` accepts must not be defaulted away, and an assembly member's identity is a
/// valid configuration identity, not a refusal.
#[test]
fn the_configuration_wire_decoder_follows_python_float_and_identity_rules() {
    let text = changed_handover(|handover| {
        handover["config"][THRESHOLD_FIELD] = json!(" 1_8.5 ");
        handover["config"][DESIGN_DAY_FIELD] = json!(true);
        handover["config"][ROOM_FIELD] = json!(20);
        handover["config"]["component_id"] = json!({
            "name": "HeatingCurve", "building": "BUI1", "unit": "APT2",
            "path": [{"import_key": "pv", "instance": "east"}]
        });
    });
    let twin = twin_from(&text).expect("Python's float spellings and an assembly identity");
    assert_bits(twin.heating_threshold_in_celsius, 18.5, "a numeric string with underscores");
    assert_bits(twin.heating_reference_temperature_in_celsius, 1.0, "Python's float(True) is 1.0");
    assert_bits(twin.room_set_temperature_in_celsius, 20.0, "an integer room");
    assert_eq!(twin.config().heat_distribution_system_type, HeatDistributionSystemType::FloorHeating);
}

/// Every non-finite spelling of every temperature reaches `__init__`'s finite check in Python's field order.
#[test]
fn every_non_finite_temperature_is_refused_with_its_field_name() {
    for field in [THRESHOLD_FIELD, DESIGN_DAY_FIELD, ROOM_FIELD] {
        for spelling in [json!("nan"), json!("inf"), json!("-inf"), json!(null)] {
            let refusal = refused(|handover| handover["config"][field] = spelling.clone());
            assert_eq!(refusal.class_name, "ValueError", "{field}: {refusal}");
            assert!(refusal.message.contains(field), "{field}: {refusal}");
            assert!(refusal.message.contains("finite temperature"), "{field}: {refusal}");
        }
    }
    let both = refused(|handover| {
        handover["config"][THRESHOLD_FIELD] = json!("nan");
        handover["config"][DESIGN_DAY_FIELD] = json!("inf");
        handover["config"][ROOM_FIELD] = json!("nan");
    });
    assert!(both.message.contains(THRESHOLD_FIELD), "Python checks the threshold first: {both}");
}

/// A design day at or above the room set temperature would make the curve divide by zero or rise without bound.
#[test]
fn a_design_day_not_colder_than_the_room_is_refused() {
    for design_day in [20.0, 21.0] {
        let refusal = refused(|handover| handover["config"][DESIGN_DAY_FIELD] = json!(design_day));
        assert_eq!(refusal.class_name, "ValueError", "{refusal}");
        assert!(refusal.message.contains("design day must be colder"), "{refusal}");
        assert!(refusal.message.contains("20.0 °C"), "{refusal}");
    }
}

/// An unresolved field, an emitter name Python's enum does not know, or a value `float` cannot convert must carry
/// the exception class Python raises at that point of its configuration decoding and construction.
#[test]
fn every_configuration_refusal_keeps_pythons_exception_class() {
    for unresolved in [json!("AUTO"), json!(""), json!("   ")] {
        assert_refusal(
            |handover| handover["config"][THRESHOLD_FIELD] = unresolved.clone(),
            "ConfigSizingError",
            "still requires sizing",
        );
    }
    assert_refusal(
        |handover| {
            handover["config"].as_object_mut().expect("config").remove(THRESHOLD_FIELD);
        },
        "ConfigSizingError",
        THRESHOLD_FIELD,
    );
    assert_refusal(
        |handover| handover["config"][EMITTER_FIELD] = json!(null),
        "ConfigSizingError",
        "still requires sizing",
    );
    for unknown in [json!("floorheating"), json!(3), json!(true), json!([])] {
        assert_refusal(
            |handover| handover["config"][EMITTER_FIELD] = unknown.clone(),
            "ValueError",
            "names no member of HeatDistributionSystemType",
        );
    }
    assert_refusal(
        |handover| handover["config"][THRESHOLD_FIELD] = json!("oops"),
        "ValueError",
        "could not convert string to float",
    );
    for not_a_number in [json!([]), json!({})] {
        assert_refusal(
            |handover| handover["config"][THRESHOLD_FIELD] = not_a_number.clone(),
            "TypeError",
            "float() argument must be a string or a real number",
        );
    }
}

/// The component identity and the run's parameters are part of the whole component's interface, as are its ports.
#[test]
fn an_invalid_identity_missing_parameters_or_a_missing_port_is_refused() {
    assert_refusal(
        |handover| {
            handover["config"].as_object_mut().expect("config").remove("component_id");
        },
        "KeyError",
        "'component_id'",
    );
    assert_refusal(
        |handover| handover["config"]["component_id"]["name"] = json!("not a name"),
        "ValueError",
        "not a usable component name",
    );
    assert_refusal(
        |handover| {
            handover.as_object_mut().expect("handover").remove("simulation_parameters");
        },
        "ValueError",
        "carries no simulation_parameters",
    );
}

/// The ports must be bound to the names Python declares, in the order the hand-over gives them.
#[test]
fn the_component_binds_its_ports_and_refuses_a_missing_one() {
    let parsed = parse(&handover());
    let inputs = HeatingCurveInputs::bind(&parsed).expect("binds");
    let outputs = HeatingCurveOutputs::bind(&parsed).expect("binds");
    assert_eq!(inputs.daily_average_outside_temperature.name, INPUT_NAMES[0]);
    assert_eq!(inputs.building_temperature_modifier.name, INPUT_NAMES[1]);
    assert_eq!(outputs.supply_temperature_set.name, OUTPUT_NAMES[0]);
    assert_eq!(outputs.heating_season.name, OUTPUT_NAMES[1]);

    let missing_port = changed_handover(|handover| {
        handover["input_names"] = json!(["DailyAverageOutsideTemperature"]);
        handover["connected_inputs"] = json!([true]);
    });
    let refusal = twin_from(&missing_port).expect_err("a missing input");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("BuildingTemperatureModifierInKelvin"), "{refusal}");
}
