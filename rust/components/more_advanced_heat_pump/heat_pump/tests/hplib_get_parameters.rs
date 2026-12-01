//! hplib 1.9's `get_parameters` as laws: its database rows, its reference-power fit and its refusals.

#![allow(clippy::expect_used, clippy::unwrap_used)] // A broken test fixture is a test error, not a twin error.

use hisim_component::PythonNumber;
use hisim_heat_pump::carnot_cop::{HeatPump, SourceType};
use hisim_heat_pump::hplib::get_parameters;

/// hplib 1.9's database, the crate's own copy of the library's table.
const DATABASE: &str = include_str!("../data/hplib_database.csv"); // source: hplib 1.9 `hplib_database.csv`

/// The database columns `HplibParams` exposes, except `EER_ref`, which hplib computes only for Generic group 1.
const PARAMETER_COLUMNS: &[&str] = &[
    "Group",
    "p1_P_el_h [1/°C]",
    "p2_P_el_h [1/°C]",
    "p3_P_el_h [-]",
    "p4_P_el_h [1/°C]",
    "p1_COP [-]",
    "p2_COP [-]",
    "p3_COP [-]",
    "p4_COP [-]",
    "P_el_h_ref [W]",
    "P_th_h_ref [W]",
    "COP_ref",
    "P_th_c_ref [W]",
    "p1_EER [-]",
    "p2_EER [-]",
    "p3_EER [-]",
    "p4_EER [-]",
    "p1_P_el_c [1/°C]",
    "p2_P_el_c [1/°C]",
    "p3_P_el_c [-]",
    "p4_P_el_c [1/°C]",
    "P_el_c_ref [W]",
];

/// One CSV line's cells, with the quoted model names that hold commas but without the quotes themselves.
fn csv_cells(line: &str) -> Vec<String> {
    let mut cells = Vec::new();
    let mut cell = String::new();
    let mut in_quotes = false;
    let mut characters = line.chars().peekable();
    while let Some(character) = characters.next() {
        match character {
            '"' if in_quotes && characters.peek() == Some(&'"') => {
                cell.push('"');
                characters.next();
            }
            '"' => in_quotes = !in_quotes,
            ',' if !in_quotes => cells.push(std::mem::take(&mut cell)),
            _ => cell.push(character),
        }
    }
    cells.push(cell);
    cells
}

/// The database's header and its rows, as cells in table order.
fn database() -> (Vec<String>, Vec<Vec<String>>) {
    let mut lines = DATABASE.lines();
    let headers = csv_cells(lines.next().expect("a header"));
    let rows: Vec<Vec<String>> = lines.filter(|line| !line.is_empty()).map(csv_cells).collect();
    for row in &rows {
        assert_eq!(row.len(), headers.len(), "a row's cell count");
    }
    (headers, rows)
}

/// One named cell of a database row.
fn cell<'a>(headers: &[String], row: &'a [String], name: &str) -> &'a str {
    let index = headers.iter().position(|header| header == name).unwrap_or_else(|| panic!("no column {name}"));
    &row[index]
}

/// A cell as `pandas.read_csv` reads it: an empty cell is a NaN, every other cell a decimal binary64.
fn cell_number(headers: &[String], row: &[String], name: &str) -> f64 {
    let text = cell(headers, row, name);
    if text.is_empty() {
        f64::NAN
    } else {
        text.parse().unwrap_or_else(|error| panic!("{name} is {text}: {error}"))
    }
}

/// A parameter field's bits, with an empty database cell standing for Python's NaN.
fn assert_cell(actual: f64, text: &str, label: &str) {
    if text.is_empty() {
        assert!(actual.is_nan(), "{label}: expected a NaN, got {actual}");
    } else {
        let expected: f64 = text.parse().unwrap_or_else(|error| panic!("{label} is {text}: {error}"));
        assert_eq!(actual.to_bits(), expected.to_bits(), "{label}: expected {text}, got {actual}");
    }
}

/// Catches a named model reading another row, dropping a coefficient or turning an empty cell into zero.
#[test]
fn every_named_model_reads_its_first_database_row() {
    let (headers, rows) = database();
    let mut models = 0;
    for row in &rows {
        let model = cell(&headers, row, "Model");
        if model == "Generic" {
            continue;
        }
        models += 1;
        let parameters = get_parameters(model, 0, 0, 0, 0)
            .unwrap_or_else(|error| panic!("the named model {model} should be readable: {error}"));
        for column in PARAMETER_COLUMNS {
            let actual = parameters.field(column).unwrap_or_else(|| panic!("{model} has no field {column}"));
            assert_cell(actual, cell(&headers, row, column), &format!("{model} {column}"));
        }
        assert!(parameters.eer_ref.is_nan(), "{model}: hplib's named rows have no computed EER_ref");
        assert_eq!(parameters.cp, 4200.0); // source: hplib 1.9 `simulate`: water cp = 4200 J/(kg K)
    }
    assert_eq!(models, 505);
}

/// Catches a generic fit that reads the wrong group's row, re-associates hplib's reference COP or fails to deliver
/// the stated full-load power at the set point.
#[test]
fn generic_fits_keep_their_reference_cop_and_stated_full_load() {
    let (headers, rows) = database();
    let generic: Vec<&Vec<String>> = rows.iter().filter(|row| cell(&headers, row, "Model") == "Generic").collect();
    assert_eq!(generic.len(), 6);
    let mut checked = 0;
    for group in [1_i64, 2, 4, 5, 6] {
        let row = generic[(group - 1) as usize];
        let p1_cop = cell_number(&headers, row, "p1_COP [-]");
        let p2_cop = cell_number(&headers, row, "p2_COP [-]");
        let p3_cop = cell_number(&headers, row, "p3_COP [-]");
        let p4_cop = cell_number(&headers, row, "p4_COP [-]");
        let reference_source = match group {
            1 | 4 => -7.0,
            2 | 5 => 0.0,
            _ => 10.0,
        }; // source: hplib 1.9 `get_parameters`: t_in_hp = [-7, 0, 10]
        let t_out_fix = 52.0; // source: hplib 1.9 `get_parameters` t_out_fix
        let t_amb_fix = -7.0; // source: hplib 1.9 `get_parameters` t_amb_fix
        let expected_cop = p1_cop * reference_source + p2_cop * t_out_fix + p3_cop + p4_cop * t_amb_fix;
        let expected_eer = if group == 1 {
            let p1_eer = cell_number(&headers, row, "p1_EER [-]");
            let p2_eer = cell_number(&headers, row, "p2_EER [-]");
            let p3_eer = cell_number(&headers, row, "p3_EER [-]");
            let p4_eer = cell_number(&headers, row, "p4_EER [-]");
            Some(p1_eer * 35.0 + p2_eer * 7.0 + p3_eer + p4_eer * 35.0) // source: hplib 1.9 cooling reference A35/W7
        } else {
            None
        };
        let cooling_share = 0.6852; // source: hplib 1.9 `get_parameters`: average P_el35/7 to P_el-7/52 share

        for t_in in [-7_i64, 0, 2, 7, 10] {
            for t_out in [35_i64, 52, 55] {
                for p_th in [2_000_i64, 10_000, 50_000] {
                    let parameters = get_parameters("Generic", group, t_in, t_out, p_th)
                        .unwrap_or_else(|error| panic!("Generic({group}, {t_in}, {t_out}, {p_th}): {error}"));
                    assert_eq!(parameters.group_id, group as f64);
                    assert_eq!(parameters.p1_cop, p1_cop);
                    assert_eq!(parameters.p2_cop, p2_cop);
                    assert_eq!(parameters.p3_cop, p3_cop);
                    assert_eq!(parameters.p4_cop, p4_cop);
                    assert_eq!(parameters.cop_ref, expected_cop);
                    assert_eq!(parameters.p_el_ref, parameters.p_th_ref / parameters.cop_ref);
                    if let Some(eer) = expected_eer {
                        assert_eq!(parameters.eer_ref, eer);
                        assert_eq!(parameters.p_el_col_ref, parameters.p_el_ref * cooling_share);
                        assert_eq!(parameters.p_th_c_ref, parameters.p_el_ref * cooling_share * eer);
                    }
                    let pump = HeatPump {
                        params: parameters,
                        source_type: SourceType::of_group(group as f64).expect("a hplib group"),
                        delta_t: PythonNumber::int(5),
                    };
                    let ambient = if group == 1 || group == 4 { t_in as f64 } else { -7.0 };
                    let results = pump
                        .hplib_simulate(t_in as f64, t_out as f64 - 5.0, ambient, 1, 0.0)
                        .expect("the fitted machine heats");
                    assert_eq!(results.outlet_temperature_in_celsius, t_out as f64);
                    assert!(
                        (results.thermal_power_in_watt - p_th as f64).abs() < 1e-6 * p_th as f64,
                        "Generic({group}, {t_in}, {t_out}, {p_th}): {} W",
                        results.thermal_power_in_watt
                    );
                    assert_eq!(
                        results.mass_flow_in_kg_per_second,
                        (results.thermal_power_in_watt / (5.0 * parameters.cp)).abs()
                    );
                    checked += 1;
                }
            }
        }
    }
    assert_eq!(checked, 225);
}

/// Catches the empty water/water row being fitted to a number: MINPACK leaves its starting point on a NaN residual.
#[test]
fn the_empty_water_water_row_leaves_the_fit_at_its_starting_point() {
    let parameters = get_parameters("Generic", 3, 0, 35, 10_000).expect("the empty row is still readable");
    assert_eq!(parameters.group_id, 3.0);
    assert!(parameters.cop_ref.is_nan());
    assert!(parameters.p_el_ref.is_nan());
    assert_eq!(parameters.p_th_ref, 1_000.0); // source: hplib 1.9 `fit_p_th_ref` calls `leastsq` from `[1000]`
    let pump = HeatPump { params: parameters, source_type: SourceType::Brine, delta_t: PythonNumber::int(5) };
    let results = pump.hplib_simulate(0.0, 30.0, -7.0, 1, 0.0).expect("NaNs are not refused");
    assert!(results.thermal_power_in_watt.is_nan());
    assert!(results.electrical_power_in_watt.is_nan());
}

/// Catches a set point whose hplib COP is at most one being fitted instead of refused with Python's `ValueError`.
#[test]
fn a_low_cop_at_the_set_point_is_refused_with_python_class_and_message() {
    let error = get_parameters("Generic", 1, -30, 20, 10_000).expect_err("the COP plane is too low");
    assert_eq!(error.class_name, "ValueError");
    assert_eq!(error.message, "COP too low! Increase t_in or decrease t_out.");
}

/// Catches a missing model or generic group returning a default row instead of pandas' `IndexError`.
#[test]
fn a_missing_model_or_generic_group_is_refused_with_index_error() {
    for (model, group) in [("NoSuchModel", 0), ("Generic", 0), ("Generic", 7)] {
        let error = get_parameters(model, group, 0, 0, 0).expect_err("no database row is selected");
        assert_eq!(error.class_name, "IndexError", "{model}/{group}");
        assert_eq!(error.message, "index 0 is out of bounds for axis 0 with size 0");
    }
}
